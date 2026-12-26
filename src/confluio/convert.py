"""Markdown to Confluence storage format (the XHTML Confluence keeps pages in).

Markdown is parsed as CommonMark plus GitHub tables and strikethrough. Raw
HTML in the Markdown is shown as text rather than passed through, because
storage format must be well-formed XML and Confluence rejects the whole page
otherwise. Fenced code becomes the Code Block macro; local images become page
attachments, which the importer uploads once the page exists; links to other
Markdown files imported alongside become links to their pages.

A few extensions carry what Markdown can't say, so that a page exported by
to_markdown.py comes back as it was:

- a ```{=confluence} fence, or `...`{=confluence} inline (Pandoc's raw
  syntax), is storage format passed through as written;
- [text](<confluence-page:KEY:Page title#anchor>) links to a page by title,
  the space key and anchor being optional and the parts percent-encoded;
- ![alt](x.png){width=400 align=center} sets the image's ac: attributes;
- "- [ ] task" / "- [x] done" lists become Confluence task lists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml

from .storage import cdata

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

MARKDOWN_SUFFIXES = (".md", ".markdown", ".mdown", ".mkd")

FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
FRONT_MATTER_LINE = re.compile(r"^([A-Za-z_][\w-]*):(.*)$", re.MULTILINE)  # front_matter() strips

# Front matter an exported file carries (see exporter.py)
PAGE_ID, VERSION, URL = "confluence_page_id", "confluence_version", "confluence_url"

RAW = "{=confluence}"  # marks a fence or code span as storage format to pass through
PAGE_LINK = "confluence-page:"
_ATTR_NAME = r"[A-Za-z][\w-]*"
_ATTR_VALUE = r'(?:"[^"]*"|[^\s"}]+(?=[\s}]))'  # quoted, or bare up to a space or the brace
IMAGE_ATTRS = re.compile(rf"\{{((?:\s*{_ATTR_NAME}={_ATTR_VALUE})*)\s*\}}")
IMAGE_ATTR = re.compile(r'([A-Za-z][\w-]*)=(?:"([^"]*)"|([^\s"}]+))')
TASK = re.compile(r"\[([ xX])\](?: +|$)")


@dataclass
class Attachment:
    path: Path  # the image on disk
    filename: str  # its name on the page, unique within the page


@dataclass
class Converted:
    storage: str
    attachments: list[Attachment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def front_matter(text: str) -> dict[str, str]:
    """The top-level `key: value` lines of a leading YAML front matter block."""
    match = FRONT_MATTER.match(text)
    if not match:
        return {}
    return {
        k: _yaml_scalar(v.lstrip(" \t").rstrip(" \t\r"))
        for k, v in FRONT_MATTER_LINE.findall(match.group(1))
    }


def split_front_matter(text: str) -> tuple[str | None, str]:
    """Strip a leading YAML front matter block. Returns (its title: value, the rest)."""
    match = FRONT_MATTER.match(text)
    if not match:
        return None, text
    return front_matter(text).get("title", "").strip() or None, text[match.end() :]


def set_front_matter(text: str, values: dict[str, str]) -> str:
    """Set keys in the front matter block (adding one if there's none),
    replacing their lines in place and keeping the file's line endings.
    Values are written as given, so quote any that need it (yaml_quote)."""
    newline = "\r\n" if "\r\n" in text else "\n"
    match = FRONT_MATTER.match(text)
    block = match.group(1) if match else ""
    for key, value in values.items():
        line = re.compile(rf"^{re.escape(key)}:.*?(?=\r?$)", re.MULTILINE)
        if line.search(block):
            new = f"{key}: {value}"
            block = line.sub(lambda _, new=new: new, block, count=1)
        else:
            block = f"{block}{newline if block else ''}{key}: {value}"
    rest = text[match.end() :] if match else text
    return f"---{newline}{block}{newline}---{newline}{rest}"


def yaml_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _yaml_scalar(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def page_title(text: str, fallback: str) -> str:
    """The title a Markdown file suggests: front matter title, else a leading
    # heading, else the fallback (normally the file name)."""
    fm_title, body = split_front_matter(text)
    return fm_title or _leading_h1(_md().parse(body)) or fallback


def to_storage(
    text: str, base_dir: Path, title: str = "", pages: dict[Path, str] | None = None
) -> Converted:
    """Convert Markdown to storage format. A leading # heading that matches the
    page title is dropped, since Confluence already shows the title above the
    body. Relative image and link paths resolve against base_dir.

    pages maps the (resolved) paths of the files imported together to their
    page titles: a link to one of them becomes a link to its page."""
    _, body = split_front_matter(text)
    md = _md()
    tokens = md.parse(body)
    exported = PAGE_ID in front_matter(text)  # its headings are the page's own
    if title and not exported and _leading_h1(tokens) == title.strip():
        tokens = tokens[3:]  # heading_open, inline, heading_close
    result = Converted("")
    env = {
        "base_dir": base_dir,
        "result": result,
        "by_path": {},
        "pages": pages or {},
        "open_links": [],  # per open link: what closes it
        "task_ids": 0,
    }
    result.storage = md.renderer.render(tokens, md.options, env)
    return result


def _md() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "xhtmlOut": True})
    md.enable(["table", "strikethrough"])
    md.core.ruler.before("text_join", "confluence", lambda state: _confluence_syntax(state.tokens))
    md.add_render_rule("fence", _render_code)
    md.add_render_rule("code_block", _render_code)
    md.add_render_rule("image", _render_image)
    md.add_render_rule("link_open", _render_link_open)
    md.add_render_rule("link_close", _render_link_close)
    md.add_render_rule(
        "confluence_raw", lambda self, tokens, idx, options, env: tokens[idx].content
    )
    for name in ("bullet_list_open", "bullet_list_close", "list_item_open", "list_item_close"):
        md.add_render_rule(name, _render_list)
    return md


def _confluence_syntax(tokens) -> None:
    """Find the extensions in the parsed tokens (see the module docstring).
    Runs before adjacent text is joined, so an escaped \\{=confluence} stays
    text."""
    for token in tokens:
        if token.type == "inline" and token.children:
            _inline_syntax(token.children)
    _task_lists(tokens)


def _inline_syntax(children) -> None:
    """Raw code spans and image attributes, which are marked by the text
    right after the code span or image."""
    for child, after in zip(children, children[1:], strict=False):
        if after.type != "text":
            continue
        if child.type == "code_inline" and after.content.startswith(RAW):
            child.type = "confluence_raw"
            after.content = after.content[len(RAW) :]
        elif child.type == "image" and (match := IMAGE_ATTRS.match(after.content)):
            child.meta["attrs"] = {
                m.group(1): m.group(2) if m.group(2) is not None else m.group(3)
                for m in IMAGE_ATTR.finditer(match.group(1))
            }
            after.content = after.content[match.end() :]


def _task_lists(tokens) -> None:
    """Mark bullet lists whose every item starts [ ] or [x] as task lists."""
    for i, token in enumerate(tokens):
        if token.type != "bullet_list_open":
            continue
        items, close = _list_items(tokens, i)
        tasks = _task_items(tokens, items)
        if not tasks or close is None:
            continue
        token.meta["tasks"] = tokens[close].meta["tasks"] = True
        for start, end, first, match in tasks:
            done = match.group(1) != " "
            tokens[start].meta["task"] = "complete" if done else "incomplete"
            tokens[end].meta["task"] = True
            first.content = first.content[match.end() :]


def _list_items(tokens, i: int) -> tuple[list[list], int | None]:
    """The [open, close] indexes of the items of the list that opens at i,
    and the index of its closing token (None if it isn't found)."""
    level, items = tokens[i].level, []
    for j in range(i + 1, len(tokens)):
        t = tokens[j]
        if t.level == level and t.type == "bullet_list_close":
            return items, j
        if t.level == level + 1 and t.type == "list_item_open":
            items.append([j, None])
        elif t.level == level + 1 and t.type == "list_item_close":
            items[-1][1] = j
    return items, None


def _task_items(tokens, items: list[list]) -> list[tuple]:
    """(open, close, first text token, [ ] match) for each item, if every
    item starts [ ] or [x]; else an empty list."""
    tasks = []
    for start, end in items:
        para, inline = tokens[start + 1], tokens[start + 2]
        first = inline.children[0] if inline.type == "inline" and inline.children else None
        if para.type != "paragraph_open" or first is None or first.type != "text":
            return []
        match = TASK.match(first.content)
        if not match:
            return []
        tasks.append((start, end, first, match))
    return tasks


def _render_list(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    if token.type == "bullet_list_open" and token.meta.get("tasks"):
        return "<ac:task-list>\n"
    if token.type == "bullet_list_close" and token.meta.get("tasks"):
        return "</ac:task-list>\n"
    if token.type == "list_item_open" and token.meta.get("task"):
        env["task_ids"] += 1
        return (
            f"<ac:task><ac:task-id>{env['task_ids']}</ac:task-id>"
            f"<ac:task-status>{token.meta['task']}</ac:task-status><ac:task-body>"
        )
    if token.type == "list_item_close" and token.meta.get("task"):
        return "</ac:task-body></ac:task>\n"
    return self.renderToken(tokens, idx, options, env)


def _leading_h1(tokens) -> str | None:
    """The plain text of a # heading that opens the document, if there is one."""
    if len(tokens) >= 3 and tokens[0].type == "heading_open" and tokens[0].tag == "h1":
        children = tokens[1].children or []
        text = "".join(c.content for c in children if c.type in ("text", "code_inline"))
        return text.strip() or None
    return None


def _render_code(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    if token.type == "fence" and token.info.strip() == RAW:
        return token.content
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
        f"<ac:plain-text-body>{cdata(token.content.rstrip(chr(10)))}</ac:plain-text-body>"
        "</ac:structured-macro>\n"
    )


def _local_path(src: str, base_dir: Path) -> Path | None:
    """The file a relative link or image points at; None for URLs and #anchors."""
    if not src or src.startswith("#") or urlparse(src).scheme:
        return None
    return (base_dir / unquote(src.split("#")[0].split("?")[0])).resolve()


def _render_link_open(self, tokens, idx, options, env) -> str:
    href = str(tokens[idx].attrGet("href") or "")
    empty = idx + 1 < len(tokens) and tokens[idx + 1].type == "link_close"
    if href.startswith(PAGE_LINK):
        target, _, anchor = href[len(PAGE_LINK) :].partition("#")
        space, _, title = target.rpartition(":")
        return _page_link(unquote(title), unquote(space), unquote(anchor), empty, env)
    path = _local_path(href, env["base_dir"])
    title = env["pages"].get(path) if path else None
    if title is None:
        if path and path.suffix.lower() in MARKDOWN_SUFFIXES:
            env["result"].warnings.append(
                f"Link to {href} left as is: that file isn't part of this import"
            )
        env["open_links"].append(None)
        return self.renderToken(tokens, idx, options, env)
    # Section anchors are dropped: Markdown slugs don't match Confluence's
    return _page_link(title, "", "", empty, env)


def _page_link(title: str, space: str, anchor: str, empty: bool, env) -> str:
    anchor_attr = f' ac:anchor="{escapeHtml(anchor)}"' if anchor else ""
    space_attr = f' ri:space-key="{escapeHtml(space)}"' if space else ""
    env["open_links"].append("</ac:link>" if empty else "</ac:link-body></ac:link>")
    return (
        f'<ac:link{anchor_attr}><ri:page ri:content-title="{escapeHtml(title)}"{space_attr} />'
        + ("" if empty else "<ac:link-body>")
    )


def _render_link_close(self, tokens, idx, options, env) -> str:
    return env["open_links"].pop() or self.renderToken(tokens, idx, options, env)


def _render_image(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    src = str(token.attrGet("src") or "")
    alt = self.renderInlineAsText(token.children or [], options, env)
    alt_attr = f' ac:alt="{escapeHtml(alt)}"' if alt else ""
    for key, value in token.meta.get("attrs", {}).items():
        if key != "alt":
            alt_attr += f' ac:{key}="{escapeHtml(value)}"'
    result: Converted = env["result"]

    scheme = urlparse(src).scheme
    if scheme in ("http", "https"):
        return f'<ac:image{alt_attr}><ri:url ri:value="{escapeHtml(src)}" /></ac:image>'
    if scheme:  # data:, file:, ... Confluence can't show these
        result.warnings.append(f"Image left out ({scheme}: URLs aren't supported): {alt or src}")
        return escapeHtml(f"[image: {alt}]" if alt else "[image]")

    path = _local_path(src, env["base_dir"])
    if path is None or not path.is_file():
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
