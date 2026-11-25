"""Markdown to Confluence storage format (the XHTML Confluence keeps pages in).

Markdown is parsed as CommonMark plus GitHub tables and strikethrough. Raw
HTML in the Markdown is shown as text rather than passed through, because
storage format must be well-formed XML and Confluence rejects the whole page
otherwise. Fenced code becomes the Code Block macro; local images become page
attachments, which the importer uploads once the page exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml

# Fence names people write, mapped to the Code Block macro's language names
LANGUAGE_ALIASES = {
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "console": "bash",
    "js": "javascript",
    "jsx": "javascript",
    "ts": "typescript",
    "py": "python",
    "yml": "yaml",
    "ps1": "powershell",
    "pwsh": "powershell",
    "cs": "csharp",
    "c#": "csharp",
    "c++": "cpp",
    "html": "xml",
    "rb": "ruby",
    "kt": "kotlin",
}

FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
FRONT_MATTER_TITLE = re.compile(r"^title:[ \t]*(.+?)[ \t]*$", re.MULTILINE)


@dataclass
class Attachment:
    path: Path  # the image on disk
    filename: str  # its name on the page, unique within the page


@dataclass
class Converted:
    storage: str
    attachments: list[Attachment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def split_front_matter(text: str) -> tuple[str | None, str]:
    """Strip a leading YAML front matter block. Returns (its title: value, the rest)."""
    match = FRONT_MATTER.match(text)
    if not match:
        return None, text
    title = FRONT_MATTER_TITLE.search(match.group(1))
    value = title.group(1).strip("\"'").strip() if title else None
    return value or None, text[match.end() :]


def page_title(text: str, fallback: str) -> str:
    """The title a Markdown file suggests: front matter title, else a leading
    # heading, else the fallback (normally the file name)."""
    fm_title, body = split_front_matter(text)
    return fm_title or _leading_h1(_md().parse(body)) or fallback


def to_storage(text: str, base_dir: Path, title: str = "") -> Converted:
    """Convert Markdown to storage format. A leading # heading that matches the
    page title is dropped, since Confluence already shows the title above the
    body. Relative image paths resolve against base_dir."""
    _, body = split_front_matter(text)
    md = _md()
    tokens = md.parse(body)
    if title and _leading_h1(tokens) == title.strip():
        tokens = tokens[3:]  # heading_open, inline, heading_close
    result = Converted("")
    env = {"base_dir": base_dir, "result": result, "by_path": {}}
    result.storage = md.renderer.render(tokens, md.options, env)
    return result


def _md() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "xhtmlOut": True})
    md.enable(["table", "strikethrough"])
    md.add_render_rule("fence", _render_code)
    md.add_render_rule("code_block", _render_code)
    md.add_render_rule("image", _render_image)
    return md


def _leading_h1(tokens) -> str | None:
    """The plain text of a # heading that opens the document, if there is one."""
    if len(tokens) >= 3 and tokens[0].type == "heading_open" and tokens[0].tag == "h1":
        children = tokens[1].children or []
        text = "".join(c.content for c in children if c.type in ("text", "code_inline"))
        return text.strip() or None
    return None


def _cdata(text: str) -> str:
    # "]]>" would end the section early, so split it across two sections
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _render_code(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    info = token.info.strip().split()
    language = LANGUAGE_ALIASES.get(info[0].lower(), info[0].lower()) if info else ""
    param = (
        f'<ac:parameter ac:name="language">{escapeHtml(language)}</ac:parameter>'
        if language
        else ""
    )
    return (
        '<ac:structured-macro ac:name="code">'
        f"{param}"
        f"<ac:plain-text-body>{_cdata(token.content.rstrip(chr(10)))}</ac:plain-text-body>"
        "</ac:structured-macro>\n"
    )


def _render_image(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    src = str(token.attrGet("src") or "")
    alt = self.renderInlineAsText(token.children or [], options, env)
    alt_attr = f' ac:alt="{escapeHtml(alt)}"' if alt else ""
    result: Converted = env["result"]

    scheme = urlparse(src).scheme
    if scheme in ("http", "https"):
        return f'<ac:image{alt_attr}><ri:url ri:value="{escapeHtml(src)}" /></ac:image>'
    if scheme:  # data:, file:, ... Confluence can't show these
        result.warnings.append(f"Image left out ({scheme}: URLs aren't supported): {alt or src}")
        return escapeHtml(f"[image: {alt}]" if alt else "[image]")

    path = (env["base_dir"] / unquote(src.split("#")[0].split("?")[0])).resolve()
    if not path.is_file():
        result.warnings.append(f"Image not found, left out: {src}")
        return escapeHtml(f"[missing image: {src}]")
    filename = _attachment_name(path, env)
    return f'<ac:image{alt_attr}><ri:attachment ri:filename="{escapeHtml(filename)}" /></ac:image>'


def _attachment_name(path: Path, env) -> str:
    """One attachment per file, named after it; a clash between two files with
    the same name gets a numeric prefix."""
    by_path: dict[Path, str] = env["by_path"]
    if path in by_path:
        return by_path[path]
    taken = set(by_path.values())
    name, n = path.name, 2
    while name in taken:
        name, n = f"{n}-{path.name}", n + 1
    by_path[path] = name
    env["result"].attachments.append(Attachment(path, name))
    return name
