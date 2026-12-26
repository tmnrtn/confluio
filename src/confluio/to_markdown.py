"""Confluence storage format to Markdown: the reverse of convert.py.

The aim is a file you can edit and send back without losing anything. What
Markdown can say (headings, paragraphs, emphasis, lists, block quotes, links,
simple tables, code blocks, images, task lists, links to pages) is written as
Markdown. Everything else (panels, mentions, status lozenges, layouts,
coloured text, ...) is kept as storage format in Pandoc's raw syntax, a
```{=confluence} block or `...`{=confluence} inline, which convert.py passes
back through unchanged. Where such an element holds ordinary content, such
as a panel's body or a layout column, only its tags are kept raw and the
content inside is Markdown, so it stays easy to edit.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import quote

from .convert import LANGUAGE_ALIASES, PAGE_LINK, RAW
from .storage import attr, attrs, close_tag, escape, items, open_tag, parse, qname, to_xml

# Elements that sit inside a paragraph's text
INLINE = {
    "a", "abbr", "b", "big", "br", "cite", "code", "del", "em", "font", "i", "img", "ins",
    "kbd", "mark", "q", "s", "small", "span", "strike", "strong", "sub", "sup", "time", "u",
    "ac:emoticon", "ac:image", "ac:inline-comment-marker", "ac:link", "ac:placeholder",
}  # fmt: skip
# Inline elements Markdown can't express whose content is ordinary text: their
# tags are kept raw around the converted content
WRAPPERS = {
    "abbr", "big", "cite", "font", "ins", "kbd", "mark", "q", "small", "span", "sub", "sup",
    "u", "ac:inline-comment-marker",
}  # fmt: skip
BLOCK = {
    "blockquote", "div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre",
    "table", "td", "th", "tr", "ul", "ac:layout", "ac:task-list",
}  # fmt: skip
HTML_CONTAINERS = {"article", "aside", "div", "section"}
# Elements of a macro or layout that hold ordinary page content
RICH = {"ac:rich-text-body", "ac:layout-cell"}
# Attributes it's safe to drop (Confluence makes new ones)
IGNORED = {"local-id", "ac:local-id", "ac:macro-id", "ac:schema-version"}
HEADINGS = {f"h{n}": n for n in range(1, 7)}
DELIMITERS = {
    "strong": "**", "b": "**", "em": "*", "i": "*", "s": "~~", "del": "~~", "strike": "~~",
}  # fmt: skip
AC_NAME = "ac:name"  # a macro's name, or a macro parameter's


@dataclass
class Exported:
    markdown: str
    images: list[str] = field(default_factory=list)  # attachments shown as Markdown images
    raw: int = 0  # pieces kept as storage format
    warnings: list[str] = field(default_factory=list)


@dataclass
class Chunk:
    kind: str  # "md", "raw", or the list it is: "ul" / "ol"
    text: str
    alt: bool = False  # a list using the other marker, so it doesn't join the one before


def to_markdown(storage: str, images: dict[str, str] | None = None) -> Exported:
    """Convert a page's storage format.

    images maps attachment file names to the (relative, /-separated) paths of
    local copies; an image whose attachment isn't in it is kept as Confluence
    markup. None treats every attachment as available: use it to learn which
    to download, from Exported.images."""
    converter = _Converter(images)
    chunks = converter.blocks(parse(storage))
    text = _render(chunks)
    return Exported(text + "\n" if text else "", converter.images, converter.raw)


class _Converter:
    def __init__(self, images: dict[str, str] | None):
        self.local_images = images
        self.images: list[str] = []
        self.raw = 0
        self.inside: set[str] = set()  # emphasis and links being written
        self.in_table = False

    # --- blocks -----------------------------------------------------------

    def blocks(self, el: ET.Element) -> list[Chunk]:
        """The content of a container element (the page, a list item, a
        panel's body, ...) as Markdown blocks. Runs of text and inline
        elements become paragraphs."""
        out: list[Chunk] = []
        run: list[str | ET.Element] = []
        for item in items(el):
            if isinstance(item, str) or qname(item.tag) in INLINE:
                run.append(item)
                continue
            self.end_paragraph(run, out)
            for chunk in self.block(item, out[-1] if out else None):
                self.add_chunk(out, chunk)
        self.end_paragraph(run, out)
        return out

    def add_chunk(self, out: list[Chunk], chunk: Chunk) -> None:
        if chunk.kind == "raw" and out and out[-1].kind == "raw":
            out[-1] = Chunk("raw", f"{out[-1].text}\n{chunk.text}")
            self.raw -= 1  # count blocks, not the pieces they're made of
        else:
            out.append(chunk)

    def end_paragraph(self, run: list[str | ET.Element], out: list[Chunk]) -> None:
        """Turn the inline content collected in `run` into a paragraph, and empty it."""
        if not run:
            return
        text = self.paragraph(run)
        run.clear()
        if text:
            self.add_chunk(out, Chunk("md", text))

    def block(self, el: ET.Element, before: Chunk | None) -> list[Chunk]:
        name = qname(el.tag)
        text = None if _attrs(el) else self.text_block(el, name)
        if text is not None:
            return [Chunk("md", text)] if text else []
        if name in ("ul", "ol"):
            return self.list_block(el, _alternates(before, name))
        if name == "hr":
            return [Chunk("md", "---")]
        chunk = self.special_block(el, name, before)
        return [chunk] if chunk else self.generic(el)

    def text_block(self, el: ET.Element, name: str) -> str | None:
        """A paragraph, heading or quote without attributes; None for anything else."""
        if name == "p":
            return self.paragraph(items(el))
        if name in HEADINGS and not _has(el, {"br"} | BLOCK):
            text = self.paragraph(items(el))
            if text.endswith("#"):  # else it reads as a closing sequence
                text = text[:-1] + "\\#"
            return f"{'#' * HEADINGS[name]} {text}" if text else ""
        if name == "blockquote":
            text = _render(self.blocks(el))
            return _prefix_lines(text, "> ", ">") if text else ""
        return None

    def special_block(self, el: ET.Element, name: str, before: Chunk | None) -> Chunk | None:
        """A table, code macro or task list, if Markdown can hold all of it."""
        kind, text, alt = "md", None, False
        if name == "table":
            text = self.table(el)
        elif name == "ac:structured-macro" and attr(el, AC_NAME) == "code":
            text = self.code(el)
        elif name == "ac:task-list":
            kind, alt = "ul", _alternates(before, "ul")
            text = self.tasks(el, alt)
        return Chunk(kind, text, alt) if text else None

    def generic(self, el: ET.Element) -> list[Chunk]:
        """Keep an element as storage format, except for any ordinary content
        inside it (a macro's rich text body, a layout cell, a div's blocks),
        which is converted between the raw tags."""
        name = qname(el.tag)
        if name in HTML_CONTAINERS and _has(el, BLOCK, deep=False):
            return [self.raw_block(open_tag(el)), *self.blocks(el), self.raw_block(close_tag(el))]
        if not any(qname(d.tag) in RICH for d in el.iter()):
            return [self.raw_block(to_xml(el))]
        out = [self.raw_block(open_tag(el))]
        for item in items(el):
            if isinstance(item, str):
                if item.strip():
                    out.append(self.raw_block(escape(item)))
            elif qname(item.tag) in RICH:
                out.append(self.raw_block(open_tag(item)))
                out.extend(self.blocks(item))
                out.append(self.raw_block(close_tag(item)))
            else:
                out.extend(self.generic(item))
        out.append(self.raw_block(close_tag(el)))
        return out

    def raw_block(self, xml: str) -> Chunk:
        self.raw += 1
        return Chunk("raw", xml)

    def list_block(self, el: ET.Element, alt: bool) -> list[Chunk]:
        name = qname(el.tag)
        extra = _attrs(el)
        start = extra.pop("start", "1") if name == "ol" else "1"
        if extra or not start.isdigit():
            return self.generic(el)
        entries = self.list_entries(el)
        if entries is None:
            return self.generic(el)
        if not entries:
            return []
        tight = all(_tight(chunks) for chunks in entries)
        lines = []
        for n, chunks in enumerate(entries, start=int(start)):
            lines.append(_list_item(_marker(name, n, alt), _render(chunks, tight)))
        return [Chunk(name, ("\n" if tight else "\n\n").join(lines), alt)]

    def list_entries(self, el: ET.Element) -> list[list[Chunk]] | None:
        """The blocks of each item of a list; None if it holds anything else."""
        entries: list[list[Chunk]] = []
        for item in items(el):
            if isinstance(item, str):
                if item.strip():
                    return None
                continue
            child = qname(item.tag)
            if child == "li" and not _attrs(item):
                entries.append(self.blocks(item))
            elif child in ("ul", "ol"):  # a list directly in a list: the old editor's nesting
                self.nest_list(entries, item, child)
            else:
                return None
        return entries

    def nest_list(self, entries: list[list[Chunk]], item: ET.Element, name: str) -> None:
        """Add a list that sits directly in a list to the last item's blocks."""
        if not entries:
            entries.append([])
        last = entries[-1][-1] if entries[-1] else None
        nested_alt = last is not None and last.kind == name and not last.alt
        entries[-1].extend(self.list_block(item, nested_alt))

    def tasks(self, el: ET.Element, alt: bool) -> str | None:
        lines = []
        for item in items(el):
            if isinstance(item, str):
                if item.strip():
                    return None
                continue
            if qname(item.tag) != "ac:task":
                return None  # nested task lists and the like stay raw
            line = self.task(item, alt)
            if line is None:
                return None
            lines.append(line)
        return "\n".join(lines) or None

    def task(self, item: ET.Element, alt: bool) -> str | None:
        """One task as a "- [ ] text" line, if its body is a single line."""
        status, body = "", None
        for part in item:
            part_name = qname(part.tag)
            if part_name == "ac:task-status":
                status = (part.text or "").strip()
            elif part_name == "ac:task-body":
                body = part
            elif part_name not in ("ac:task-id", "ac:task-uuid"):
                return None
        text = self.single_paragraph(body) if body is not None else ""
        if text is None or "\n" in text:
            return None
        mark = "x" if status == "complete" else " "
        return f"{'*' if alt else '-'} [{mark}] {text}".rstrip()

    def code(self, el: ET.Element) -> str | None:
        if set(_attrs(el)) - {AC_NAME}:
            return None
        language, body = "", ""
        for child in el:
            name = qname(child.tag)
            if name == "ac:parameter" and attr(child, AC_NAME) == "language":
                language = (child.text or "").strip()
            elif name == "ac:plain-text-body":
                body = child.text or ""
            else:
                return None
        # an alias would come back as a different language
        if not re.fullmatch(r"[\w+#.-]*", language) or language.lower() in LANGUAGE_ALIASES:
            return None
        fence = "`" * max(3, _longest_run(body, "`") + 1)
        return f"{fence}{language}\n{body.rstrip(chr(10))}\n{fence}"

    def table(self, el: ET.Element) -> str | None:
        """A GitHub table, if the table fits one: a header row then plain
        rows, no merged or coloured cells, and only text in each cell.
        Column widths aren't kept."""
        rows = _table_rows(el)
        if rows is None:
            return None
        cells: list[list[tuple[str, str, str]]] = []
        self.in_table = True
        try:
            for tr in rows:
                if qname(tr.tag) != "tr" or _attrs(tr):
                    return None
                row = []
                for cell in tr:
                    found = self.table_cell(cell)
                    if found is None:
                        return None
                    row.append(found)
                cells.append(row)
        finally:
            self.in_table = False
        return _table_markdown(cells)

    def table_cell(self, cell: ET.Element) -> tuple[str, str, str] | None:
        """A cell's tag, its text and its alignment, if it fits a GitHub table."""
        name = qname(cell.tag)
        extra = _attrs(cell)
        for span in ("rowspan", "colspan"):
            if extra.get(span) == "1":
                del extra[span]
        align = ""
        style = extra.pop("style", "")
        if style:
            match = re.fullmatch(r"\s*text-align:\s*(left|center|right);?\s*", style)
            if not match:
                return None
            align = match.group(1)
        text = self.single_paragraph(cell)
        if name not in ("th", "td") or extra or text is None or "\n" in text:
            return None
        return name, text, align

    def single_paragraph(self, el: ET.Element) -> str | None:
        """An element's content as one paragraph, if it is only text and
        inline elements, or one plain <p> of them."""
        content = [i for i in items(el) if not (isinstance(i, str) and not i.strip())]
        if (
            len(content) == 1
            and not isinstance(content[0], str)
            and qname(content[0].tag) == "p"
            and not _attrs(content[0])
        ):
            el = content[0]
        elif not all(isinstance(i, str) or qname(i.tag) in INLINE for i in content):
            return None
        if _has(el, BLOCK):
            return None
        return self.paragraph(items(el))

    # --- inline -----------------------------------------------------------

    def paragraph(self, source: Iterable[str | ET.Element]) -> str:
        return _finish(self.inline(source))

    def inline(self, source: Iterable[str | ET.Element]) -> str:
        pieces: list[str | _Emphasis] = []
        for item in source:
            if isinstance(item, str):
                pieces.append(_escape_text(re.sub(r"[ \t\r\n]+", " ", item)))
            else:
                pieces.append(self.inline_element(item))
        return _join(pieces)

    def inline_element(self, el: ET.Element) -> str | _Emphasis:
        name = qname(el.tag)
        extra = _attrs(el)
        converted = None
        if not extra:
            converted = self.plain_inline(el, name)
        if converted is None and "a" not in self.inside:
            if name == "a" and set(extra) == {"href"}:
                converted = self.link(el)
            elif name == "ac:link":
                converted = self.page_link(el)
        if name == "ac:image":
            converted = self.image(el)
        if converted is not None:
            return converted
        if name in WRAPPERS and not _has(el, BLOCK):
            return (
                self.raw_inline(open_tag(el))
                + self.inline(items(el))
                + (self.raw_inline(close_tag(el)))
            )
        return self.raw_inline(to_xml(el))

    def plain_inline(self, el: ET.Element, name: str) -> str | _Emphasis | None:
        """An inline element without attributes; None if Markdown has nothing for it."""
        if name in DELIMITERS:
            return self.emphasis(el, DELIMITERS[name])
        if name == "code" and not len(el):
            return self.code_span(el.text or "")
        if name == "br":
            return "\\\n"
        if name == "span":
            return self.inline(items(el))
        return None

    def emphasis(self, el: ET.Element, delimiter: str) -> str | _Emphasis:
        if delimiter in self.inside:  # <strong> in <strong>: once is enough
            return self.inline(items(el))
        self.inside.add(delimiter)
        try:
            inner = self.inline(items(el))
        finally:
            self.inside.discard(delimiter)
        lead, core, trail = re.fullmatch(
            r"((?:\s|\\\n)*)(.*?)((?:\s|\\\n)*)", inner, re.DOTALL
        ).groups()
        if not core:
            return inner
        raw_open = _code_span(open_tag(el), self.in_table) + RAW
        raw_close = _code_span(close_tag(el), self.in_table) + RAW
        return _Emphasis(delimiter, core, lead, trail, raw_open, raw_close)

    def link(self, el: ET.Element) -> str:
        href = el.get("href", "")
        self.inside.add("a")
        try:
            text = self.inline(items(el))
        finally:
            self.inside.discard("a")
        if text == _escape_text(href) and re.fullmatch(r"(https?|mailto):[^\s<>]+", href):
            return f"<{href}>"
        return f"[{text}]({_destination(href)})"

    def page_link(self, el: ET.Element) -> str | None:
        extra = _attrs(el)
        anchor = extra.pop("ac:anchor", "")
        if extra:
            return None
        page, text = None, ""
        for child in el:
            name = qname(child.tag)
            if name == "ri:page" and page is None:
                page = _attrs(child)
            elif name == "ac:plain-text-link-body":
                text = _escape_text(re.sub(r"\s+", " ", child.text or ""))
            elif name == "ac:link-body":
                self.inside.add("a")
                try:
                    text = self.inline(items(child))
                finally:
                    self.inside.discard("a")
            else:
                return None
        if page is None:
            return None
        title = page.pop("ri:content-title", "")
        space = page.pop("ri:space-key", "")
        if page or not title:
            return None
        safe = " !$&'()*+,;=@[]~/"
        target = (f"{quote(space, safe=safe)}:" if space else "") + quote(title, safe=safe)
        if anchor:
            target += "#" + quote(anchor, safe=safe)
        return f"[{text.strip()}](<{PAGE_LINK}{target}>)"

    def image(self, el: ET.Element) -> str | None:
        extra = _attrs(el)
        alt = extra.pop("ac:alt", "")
        options = []
        for key, value in extra.items():
            if not key.startswith("ac:") or re.search(r'["}\n]', value):
                return None
            value = value if re.fullmatch(r"[\w.%-]+", value) else f'"{value}"'
            options.append(f"{key[3:]}={value}")
        children = list(el)
        if len(children) != 1 or (el.text or "").strip():
            return None
        destination = self.image_destination(children[0])
        if destination is None:
            return None
        attributes = "{" + " ".join(options) + "}" if options else ""
        return f"![{_escape_text(alt)}]({destination}){attributes}"

    def image_destination(self, resource: ET.Element) -> str | None:
        """Where an image's ri:url or ri:attachment points, as a Markdown
        link destination; None if Markdown can't point there."""
        source = _attrs(resource)
        kind = qname(resource.tag)
        if kind == "ri:url":
            src = source.pop("ri:value", "")
            if source or not src:
                return None
            return _destination(src)
        if kind != "ri:attachment":
            return None
        filename = source.pop("ri:filename", "")
        source.pop("ri:version-at-save", None)
        if source or not filename:
            return None
        if self.local_images is None:
            local = filename
        elif filename in self.local_images:
            local = self.local_images[filename]
        else:
            return None
        if filename not in self.images:
            self.images.append(filename)
        return quote(local, safe="/")

    def code_span(self, text: str) -> str:
        text = re.sub(r"[ \t\r\n]+", " ", text)
        return _code_span(text, self.in_table) if text.strip() else text

    def raw_inline(self, xml: str) -> str:
        self.raw += 1
        return _code_span(xml.replace("\n", " "), self.in_table) + RAW


@dataclass
class _Emphasis:
    """Emphasis whose delimiters are chosen once its neighbours are known:
    CommonMark won't see ** as emphasis in some positions (a word right
    after "**(x)**", say), so there it is written with raw tags instead."""

    delimiter: str
    core: str
    lead: str
    trail: str
    raw_open: str
    raw_close: str

    def render(self, before: str, after: str) -> str:
        char = self.delimiter[0]
        opens = not (before == char or (_is_punct(self.core[0]) and before and _is_word(before)))
        closes = not (after == char or (_is_punct(self.core[-1]) and after and _is_word(after)))
        if opens and closes:
            return f"{self.lead}{self.delimiter}{self.core}{self.delimiter}{self.trail}"
        return f"{self.lead}{self.raw_open}{self.core}{self.raw_close}{self.trail}"

    def first_char(self) -> str:
        return (self.lead or self.delimiter)[0]


def _join(pieces: list[str | _Emphasis]) -> str:
    out = ""
    for i, piece in enumerate(pieces):
        if isinstance(piece, _Emphasis):
            after = ""
            for later in pieces[i + 1 :]:
                after = later.first_char() if isinstance(later, _Emphasis) else later[:1]
                if after:
                    break
            out += piece.render(out[-1:], after)
        else:
            out += piece
    return out


def _table_rows(el: ET.Element) -> list[ET.Element] | None:
    """A table's rows, wherever they are; None if it has more than rows."""
    rows = []
    for part in el:
        name = qname(part.tag)
        if name in ("thead", "tbody", "tfoot"):
            rows.extend(part)
        elif name == "tr":
            rows.append(part)
        elif name != "colgroup":
            return None
    return rows


def _table_markdown(cells: list[list[tuple[str, str, str]]]) -> str | None:
    """The GitHub table for rows of (tag, text, alignment) cells, if they're
    a header row then plain rows, each column aligned one way."""
    if not cells or not cells[0]:
        return None
    width = len(cells[0])
    if any(len(row) != width for row in cells):
        return None
    if any(name != "th" for name, _, _ in cells[0]):
        return None
    if any(name != "td" for row in cells[1:] for name, _, _ in row):
        return None
    aligns = []
    for column in range(width):
        found = {row[column][2] for row in cells}
        if len(found) > 1:
            return None
        aligns.append(found.pop())
    rule = {"": "---", "left": ":---", "center": ":---:", "right": "---:"}
    lines = [[text for _, text, _ in row] for row in cells]
    lines.insert(1, [rule[a] for a in aligns])
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def _is_punct(char: str) -> bool:
    return unicodedata.category(char)[0] in "PS"


def _is_word(char: str) -> bool:
    return not char.isspace() and not _is_punct(char)


def _alternates(before: Chunk | None, kind: str) -> bool:
    """Whether a list needs the other marker, to not join the same kind of list just before it."""
    return before is not None and before.kind == kind and not before.alt


def _attrs(el: ET.Element) -> dict[str, str]:
    return {k: v for k, v in attrs(el).items() if k not in IGNORED}


def _has(el: ET.Element, names: set[str], deep: bool = True) -> bool:
    """Whether a descendant (or with deep=False, a child) is one of names."""
    found = el.iter() if deep else iter(el)
    return any(qname(d.tag) in names for d in found if d is not el)


def _escape_text(text: str) -> str:
    text = re.sub(r"([\\`*\[\]<|])", r"\\\1", text)
    text = re.sub(r"~{2,}", lambda m: "\\~" * len(m.group(0)), text)
    text = re.sub(r"&(?=#?\w+;)", r"\\&", text)
    text = text.replace("{=", "\\{=")
    return "".join(
        "\\_"
        if c == "_"
        and not (0 < i < len(text) - 1 and text[i - 1].isalnum() and text[i + 1].isalnum())
        else c
        for i, c in enumerate(text)
    )


def _finish(text: str) -> str:
    """Tidy a paragraph: no hard breaks or spaces at its ends, and nothing at
    the start of a line that would read as a heading, list, quote, ..."""
    text = _trim_breaks(text)
    lines = []
    for line in text.split("\n"):
        line = line.lstrip(" ")
        if line[:1] in ("#", ">", "+", "-", "="):
            line = "\\" + line
        elif match := re.match(r"(\d{1,9})([.)])", line):
            line = f"{match.group(1)}\\{line[len(match.group(1)) :]}"
        lines.append(line)
    return "\n".join(lines)


def _trim_breaks(text: str) -> str:
    """text without whitespace or hard breaks (backslash, newline) at its ends."""
    start, end = 0, len(text)
    while start < end:
        if text[start].isspace():
            start += 1
        elif text.startswith("\\\n", start):
            start += 2
        else:
            break
    while end > start:
        if text.endswith("\\\n", start, end):
            end -= 2
        elif text[end - 1].isspace():
            end -= 1
        else:
            break
    return text[start:end]


def _longest_run(text: str, char: str) -> int:
    return max((len(m) for m in re.findall(f"{re.escape(char)}+", text)), default=0)


def _code_span(text: str, in_table: bool) -> str:
    if in_table:
        text = text.replace("|", "\\|")
    fence = "`" * (_longest_run(text, "`") + 1)
    edge_space = text.startswith(" ") and text.endswith(" ")
    pad = " " if text.startswith("`") or text.endswith("`") or edge_space else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _destination(url: str) -> str:
    if not re.search(r"[\s()<>]", url):
        return url
    if re.search(r"[<>\n]", url):
        return quote(url, safe="/:?#[]@!$&'*+,;=%~")
    return f"<{url}>"


def _tight(chunks: list[Chunk]) -> bool:
    """A list item that can sit in a tight list: at most a paragraph then lists."""
    rest = chunks[1:] if chunks and chunks[0].kind == "md" else chunks
    return all(c.kind in ("ul", "ol") for c in rest)


def _render(chunks: list[Chunk], tight: bool = False) -> str:
    out = []
    for i, chunk in enumerate(chunks):
        if chunk.kind == "raw":
            fence = "`" * max(3, _longest_run(chunk.text, "`") + 1)
            text = f"{fence}{RAW}\n{chunk.text}\n{fence}"
        else:
            text = chunk.text
        if i:
            out.append("\n" if tight and chunk.kind in ("ul", "ol") else "\n\n")
        out.append(text)
    return "".join(out)


def _marker(name: str, n: int, alt: bool) -> str:
    """The marker of item n of a list; alt picks the other delimiter or bullet."""
    if name == "ol":
        return f"{n}{')' if alt else '.'} "
    return "* " if alt else "- "


def _list_item(marker: str, body: str) -> str:
    if not body:
        return marker.rstrip()
    pad = " " * len(marker)
    first, *rest = body.split("\n")
    return marker + first + "".join("\n" + (pad + line if line else "") for line in rest)


def _prefix_lines(text: str, prefix: str, empty: str) -> str:
    return "\n".join(prefix + line if line else empty for line in text.split("\n"))
