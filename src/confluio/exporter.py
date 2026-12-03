"""Export Confluence pages as Markdown files, ready to edit and send back, or
as PDFs, to read or share.

Each page becomes "<title>.md" with front matter naming the page and the
version exported, which is what lets the importer update that page later and
notice if someone changed it in Confluence meanwhile. Images attached to the
page are saved beside it in "<title>.assets/". As a PDF it's "<title>.pdf",
images included (see pdf.py).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .client import ConfluenceClient, ConfluenceError, parse_page_id
from .convert import PAGE_ID, URL, VERSION, to_storage, yaml_quote
from .pdf import page_pdf
from .storage import plain_text
from .to_markdown import to_markdown

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{device}{n}" for device in ("COM", "LPT") for n in range(1, 10)
}


@dataclass
class ExportResult:
    page: str  # as asked for: a URL or id
    title: str = ""
    path: Path | None = None
    images: int = 0  # images saved
    raw: int = 0  # pieces kept as Confluence markup
    warnings: list[str] = field(default_factory=list)
    error: str = ""  # set when nothing was written


def safe_filename(name: str, limit: int = 120) -> str:
    """A file name that works on Windows, macOS and Linux."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip().rstrip(". ")
    stem, dot, suffix = name.rpartition(".") if "." in name[1:] else (name, "", "")
    stem = stem[: limit - len(dot + suffix)].rstrip(". ")
    if stem.upper() in WINDOWS_RESERVED:
        stem += "_"
    return f"{stem}{dot}{suffix}" if stem else ""


def export_pages(
    client: ConfluenceClient,
    pages: list[str],
    folder: Path,
    replace: bool = False,
    progress: Callable[[int, int], None] = lambda done, total: None,
    pdf: bool = False,
) -> list[ExportResult]:
    """Export each page (a URL or id) into folder, as Markdown or with pdf as
    PDF. A page that fails is recorded in its result and the rest carry on.
    Existing files are only overwritten with replace, since a Markdown file
    may hold edits not yet sent back."""
    results, used = [], set()
    progress(0, len(pages))
    for done, page in enumerate(pages, start=1):
        result = ExportResult(page.strip())
        results.append(result)
        try:
            (_export_pdf if pdf else _export)(client, result, folder, replace, used)
        except (ConfluenceError, ValueError, OSError) as e:
            result.error = str(e)
        progress(done, len(pages))
    return results


def _export(
    client: ConfluenceClient, result: ExportResult, folder: Path, replace: bool, used: set
) -> None:
    page_id = parse_page_id(result.page)
    if not page_id:
        raise ValueError("No page given")
    page = client.page(page_id, body=True)
    result.title = page.get("title", "")
    storage = page["body"]["storage"]["value"]
    version = page["version"]["number"]

    path = _target(result.title, page_id, folder, ".md", replace, used)
    stem = path.stem

    images = _save_images(client, page_id, storage, folder / f"{stem}.assets", result)
    converted = to_markdown(storage, images)
    result.raw = converted.raw
    front = {
        "title": yaml_quote(result.title),
        PAGE_ID: page_id,
        VERSION: str(version),
        URL: client.page_url(page),
    }
    text = "---\n" + "".join(f"{k}: {v}\n" for k, v in front.items()) + "---\n\n"
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(text + converted.markdown, encoding="utf-8")
    result.path = path

    # Check the file converts back to what the page says, so a re-import
    # doesn't quietly lose something
    again = to_storage(text + converted.markdown, folder, result.title).storage
    if plain_text(again) != plain_text(storage):
        result.warnings.append(
            "The Markdown doesn't convert back to exactly the page's text; "
            "compare before sending it back"
        )


def _target(title: str, page_id: str, folder: Path, suffix: str, replace: bool, used: set) -> Path:
    """Where a page's file goes: named after its title, and not over a file
    already there unless replace."""
    stem = base = safe_filename(title) or page_id
    n = 2
    while stem.lower() in used:  # two pages with one title, from different spaces
        stem, n = f"{base} ({n})", n + 1
    used.add(stem.lower())
    path = folder / f"{stem}{suffix}"
    if path.exists() and not replace:
        raise ValueError(f"{path.name} is already in the folder (tick Replace to overwrite it)")
    return path


def _export_pdf(
    client: ConfluenceClient, result: ExportResult, folder: Path, replace: bool, used: set
) -> None:
    page_id = parse_page_id(result.page)
    if not page_id:
        raise ValueError("No page given")
    page = client.page_html(page_id)
    result.title = page.get("title", "")
    path = _target(result.title, page_id, folder, ".pdf", replace, used)
    made = page_pdf(client, page)
    folder.mkdir(parents=True, exist_ok=True)
    path.write_bytes(made.pdf)
    result.path, result.images, result.warnings = path, made.images, made.warnings


def _save_images(
    client: ConfluenceClient, page_id: str, storage: str, assets: Path, result: ExportResult
) -> dict[str, str]:
    """Download the attachments the page shows as images. Returns local
    paths by attachment name; one that can't be saved stays on the page as
    Confluence markup instead."""
    wanted = to_markdown(storage).images
    if not wanted:
        return {}
    by_name = {a.get("title"): a for a in client.attachments(page_id)}
    saved: dict[str, str] = {}
    taken: set[str] = set()
    for name in wanted:
        attachment = by_name.get(name)
        if attachment is None:
            result.warnings.append(f"Image {name} isn't attached to the page; left as is")
            continue
        local = safe_filename(name) or "image"
        n = 2
        while local.lower() in taken:
            local, n = f"{n}-{safe_filename(name) or 'image'}", n + 1
        taken.add(local.lower())
        try:
            data = client.download(attachment)
            assets.mkdir(parents=True, exist_ok=True)
            (assets / local).write_bytes(data)
        except (ConfluenceError, OSError) as e:
            result.warnings.append(f"Couldn't save image {name} ({e}); left as is")
            continue
        saved[name] = f"{assets.name}/{local}"
        result.images += 1
    return saved
