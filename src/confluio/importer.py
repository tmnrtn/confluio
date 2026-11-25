"""Import a Markdown file as a new Confluence page."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .client import ConfluenceClient, ConfluenceError, parse_page_id
from .convert import page_title, to_storage


@dataclass
class ImportResult:
    page_id: str
    title: str
    url: str
    attachments: int = 0  # images uploaded
    warnings: list[str] = field(default_factory=list)


def read_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")  # -sig: Windows editors add a BOM


def suggested_title(path: Path) -> str:
    return page_title(read_markdown(path), path.stem)


def import_markdown(
    client: ConfluenceClient,
    path: Path,
    space_key: str,
    title: str,
    parent: str = "",
    progress: Callable[[int, int], None] = lambda done, total: None,
) -> ImportResult:
    """Create the page, then upload the local images it references. A failed
    image upload is reported as a warning: the page already exists by then."""
    title = title.strip()
    if not title:
        raise ValueError("The page needs a title")
    converted = to_storage(read_markdown(path), path.parent, title)
    total = 1 + len(converted.attachments)
    progress(0, total)

    space = client.space_by_key(space_key.strip())
    parent_id = parse_page_id(parent)
    if parent_id:
        parent_page = client.page(parent_id)
        if str(parent_page.get("spaceId")) != str(space["id"]):
            raise ConfluenceError(
                f"The parent page '{parent_page.get('title')}' isn't in space {space['key']}"
            )

    page = client.create_page(space["id"], title, converted.storage, parent_id)
    progress(1, total)
    result = ImportResult(page["id"], title, client.page_url(page), warnings=converted.warnings)
    for i, attachment in enumerate(converted.attachments, start=2):
        try:
            client.upload_attachment(page["id"], attachment.path, attachment.filename)
            result.attachments += 1
        except (ConfluenceError, OSError) as e:
            result.warnings.append(f"Couldn't upload {attachment.filename}: {e}")
        progress(i, total)
    return result
