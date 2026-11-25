"""Import Markdown files as new Confluence pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .client import ConfluenceClient, ConfluenceError, parse_page_id
from .convert import page_title, to_storage


@dataclass
class ImportResult:
    path: Path
    title: str
    page_id: str = ""
    url: str = ""
    attachments: int = 0  # images uploaded
    warnings: list[str] = field(default_factory=list)
    error: str = ""  # set when the page wasn't created


def read_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")  # -sig: Windows editors add a BOM


def suggested_title(path: Path) -> str:
    return page_title(read_markdown(path), path.stem)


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


def import_files(
    client: ConfluenceClient,
    files: list[tuple[Path, str]],
    space_key: str,
    parent: str = "",
    progress: Callable[[int, int], None] = lambda done, total: None,
    pages: dict[Path, str] | None = None,
) -> list[ImportResult]:
    """Create one page per (Markdown file, title), in order, each followed by
    the upload of the local images it references.

    Problems with the batch as a whole (titles, space, parent) raise before
    anything is created. After that a file that fails is recorded in its
    result and the rest carry on; a failed image upload is a warning, since
    its page already exists. pages defaults to the batch's own files; pass a
    wider map to also link to pages created by an earlier run."""
    check_titles(files)
    converted = [
        to_storage(read_markdown(path), path.parent, title, pages or link_targets(files))
        for path, title in files
    ]
    total = sum(1 + len(c.attachments) for c in converted)
    progress(0, total)

    space = client.space_by_key(space_key.strip())
    parent_id = parse_page_id(parent)
    if parent_id:
        parent_page = client.page(parent_id)
        if str(parent_page.get("spaceId")) != str(space["id"]):
            raise ConfluenceError(
                f"The parent page '{parent_page.get('title')}' isn't in space {space['key']}"
            )

    results, done = [], 0
    for (path, title), page_body in zip(files, converted, strict=True):
        result = ImportResult(path, title.strip(), warnings=list(page_body.warnings))
        results.append(result)
        try:
            page = client.create_page(space["id"], result.title, page_body.storage, parent_id)
        except ConfluenceError as e:
            result.error = str(e)
            done += 1 + len(page_body.attachments)
            progress(done, total)
            continue
        result.page_id, result.url = page["id"], client.page_url(page)
        done += 1
        progress(done, total)
        for attachment in page_body.attachments:
            try:
                client.upload_attachment(page["id"], attachment.path, attachment.filename)
                result.attachments += 1
            except (ConfluenceError, OSError) as e:
                result.warnings.append(f"Couldn't upload {attachment.filename}: {e}")
            done += 1
            progress(done, total)
    return results
