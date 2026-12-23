"""Import Markdown files as Confluence pages: new ones, or new versions of
existing ones."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path

from .client import ConfluenceClient, ConfluenceError, normalise_site, parse_page_id
from .convert import (
    PAGE_ID,
    URL,
    VERSION,
    Attachment,
    Converted,
    front_matter,
    page_title,
    set_front_matter,
    to_storage,
)
from .storage import parse

UPDATE_MESSAGE = "Updated from Markdown with confluio"


@dataclass
class ImportResult:
    path: Path
    title: str
    page_id: str = ""
    url: str = ""
    updated: bool = False  # an existing page got a new version
    version: int = 0
    attachments: int = 0  # images uploaded
    warnings: list[str] = field(default_factory=list)
    error: str = ""  # set when the page wasn't created or updated
    status: int | None = None  # the HTTP status Confluence refused it with, if any


def read_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")  # -sig: Windows editors add a BOM


def suggested_title(path: Path) -> str:
    return page_title(read_markdown(path), path.stem)


def exported_page(text: str) -> str:
    """The page a file was exported from (its front matter), as a URL or id."""
    meta = front_matter(text)
    return meta.get(URL) or meta.get(PAGE_ID, "")


def link_targets(files: list[tuple[Path, str]]) -> dict[Path, str]:
    """Page titles by resolved path, so links between the files become page links."""
    return {path.resolve(): title.strip() for path, title in files}


def check_titles(files: list[tuple[Path, str]]) -> None:
    """Confluence refuses two pages with one title in a space, so catch it
    before creating anything."""
    seen: dict[str, Path] = {}
    for path, title in files:
        title = title.strip()
        if not title:
            raise ValueError(f"{path.name} needs a page title")
        if title.lower() in seen:
            raise ValueError(f"{seen[title.lower()].name} and {path.name} have the same title")
        seen[title.lower()] = path


def check_targets(files: list[tuple[Path, str]], targets: dict[Path, str]) -> dict[Path, str]:
    """Page ids by file, for the files that update a page. Raises if a
    target isn't a page or two files would update the same page."""
    ids, seen = {}, {}
    for path, _ in files:
        page_id = parse_page_id(targets.get(path, ""))
        if not page_id:
            continue
        if page_id in seen:
            raise ValueError(f"{seen[page_id].name} and {path.name} would update the same page")
        seen[page_id], ids[path] = path, page_id
    return ids


def import_files(
    client: ConfluenceClient,
    files: list[tuple[Path, str]],
    space_key: str = "",
    parent: str = "",
    progress: Callable[[int, int], None] = lambda done, total: None,
    pages: dict[Path, str] | None = None,
    targets: dict[Path, str] | None = None,
    overwrite: bool | Collection[Path] = False,
) -> list[ImportResult]:
    """Send one page per (Markdown file, title), in order, each followed by
    the upload of the local images it references.

    A file with a target (a page URL or id in targets) replaces that page's
    title and content; the others become new pages in the space, under the
    parent if given. A file exported from that page (see exporter.py)
    carries the version it was exported at: if the page has changed since,
    it is left alone unless overwrite (True for every file, or the files
    it may overwrite). After sending, such a file's front
    matter is updated to the page's new version, ready for the next round.

    Problems with the batch as a whole (titles, space, parent, markup) raise
    before anything is sent. After that a file that fails is recorded in its
    result and the rest carry on; a failed image upload is a warning, since
    its page already exists. pages defaults to the batch's own files; pass a
    wider map to also link to pages created by an earlier run."""
    check_titles(files)
    page_ids = check_targets(files, targets or {})
    texts = [read_markdown(path) for path, _ in files]
    converted = [
        to_storage(text, path.parent, title, pages or link_targets(files))
        for (path, title), text in zip(files, texts, strict=True)
    ]
    _check_markup(files, converted)
    total = sum(1 + len(c.attachments) for c in converted)
    progress(0, total)

    space, parent_id = None, parse_page_id(parent)
    if len(page_ids) < len(files):  # some pages are new
        space = _space_for_new_pages(client, space_key, parent_id)

    results, done = [], 0
    for (path, title), text, page_body in zip(files, texts, converted, strict=True):
        result = ImportResult(path, title.strip(), warnings=list(page_body.warnings))
        results.append(result)
        page_id = page_ids.get(path)
        try:
            page = _send(client, page_id, space, parent_id, result, text, page_body, overwrite)
        except ConfluenceError as e:
            result.error, result.status = str(e), e.status
            done += 1 + len(page_body.attachments)
            progress(done, total)
            continue
        result.page_id, result.url = page["id"], client.page_url(page)
        result.version = (page.get("version") or {}).get("number", 1)
        done += 1
        progress(done, total)
        _record_page(path, text, result)
        existing = {}
        if page_id and page_body.attachments:
            existing = _attachment_sizes(client, page_id, result)
        for attachment in page_body.attachments:
            _upload(client, page["id"], attachment, existing, bool(page_id), result)
            done += 1
            progress(done, total)
    return results


def _send(
    client: ConfluenceClient,
    page_id: str | None,
    space: dict | None,
    parent_id: str,
    result: ImportResult,
    text: str,
    page_body: Converted,
    overwrite: bool | Collection[Path],
) -> dict:
    """Update the file's target page, or create a new page in the space."""
    if page_id:
        allowed = overwrite if isinstance(overwrite, bool) else result.path in overwrite
        return _update(client, page_id, result, text, page_body, allowed)
    return client.create_page(space["id"], result.title, page_body.storage, parent_id)


def _check_markup(files: list[tuple[Path, str]], converted: list[Converted]) -> None:
    """Raise if a page's storage format isn't well-formed XML."""
    for (path, _), page_body in zip(files, converted, strict=True):
        try:
            parse(page_body.storage)
        except ValueError as e:
            raise ValueError(f"{path.name}: {e}; check its {{=confluence}} parts") from e


def _space_for_new_pages(client: ConfluenceClient, space_key: str, parent_id: str) -> dict:
    """The space new pages go in. Raises if there's none, or if the parent
    page isn't in it."""
    if not space_key.strip():
        raise ValueError("Enter the space for the new pages")
    space = client.space_by_key(space_key.strip())
    if parent_id:
        parent_page = client.page(parent_id)
        if str(parent_page.get("spaceId")) != str(space["id"]):
            raise ConfluenceError(
                f"The parent page '{parent_page.get('title')}' isn't in space {space['key']}"
            )
    return space


def _upload(
    client: ConfluenceClient,
    page_id: str,
    attachment: Attachment,
    existing: dict,
    replace: bool,
    result: ImportResult,
) -> None:
    """Upload an image unless the page has it already; a failure is a warning."""
    try:
        if existing.get(attachment.filename) != attachment.path.stat().st_size:
            client.upload_attachment(page_id, attachment.path, attachment.filename, replace=replace)
            result.attachments += 1
    except (ConfluenceError, OSError) as e:
        result.warnings.append(f"Couldn't upload {attachment.filename}: {e}")


def _update(
    client: ConfluenceClient,
    page_id: str,
    result: ImportResult,
    text: str,
    page_body: Converted,
    overwrite: bool,
) -> dict:
    current = client.page(page_id)
    version = (current.get("version") or {}).get("number", 0)
    meta = front_matter(text)
    if meta.get(PAGE_ID) == page_id:  # the file came from this page
        exported_from = meta.get(URL, "")
        if exported_from and normalise_site(exported_from) != client.base:
            raise ConfluenceError(
                f"This file came from {normalise_site(exported_from)}, "
                f"not {client.base}: its page {page_id} there is another page"
            )
        base = meta.get(VERSION, "")
        if base.isdigit() and int(base) != version and not overwrite:
            raise ConfluenceError(
                f"Page changed in Confluence since this file was exported (version {base}, "
                f"now {version}). Export it again and redo the edits, or choose to overwrite them"
            )
    result.updated = True
    return client.update_page(page_id, result.title, page_body.storage, version + 1, UPDATE_MESSAGE)


def _attachment_sizes(client: ConfluenceClient, page_id: str, result: ImportResult) -> dict:
    """File sizes of the page's attachments by name: an image of the same
    name and size is taken to be unchanged and isn't uploaded again."""
    try:
        return {a.get("title"): a.get("fileSize") for a in client.attachments(page_id)}
    except ConfluenceError as e:
        result.warnings.append(f"Couldn't list the page's attachments, uploading all: {e}")
        return {}


def _record_page(path: Path, text: str, result: ImportResult) -> None:
    """Point an exported file's front matter at the page it went to, and the
    version it is now, so the next update checks against that."""
    if PAGE_ID not in front_matter(text):
        return
    values = {PAGE_ID: result.page_id, VERSION: str(result.version), URL: result.url}
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:  # keep the line endings
            current = f.read()
        bom = path.read_bytes().startswith(b"\xef\xbb\xbf")
        with path.open("w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
            f.write(set_front_matter(current, values))
    except OSError as e:
        result.warnings.append(f"Couldn't record the new version in {path.name}: {e}")
