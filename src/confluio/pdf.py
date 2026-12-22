"""Export Confluence pages as PDF files, to read or share.

The page comes from Confluence already rendered to HTML (its "export view",
where macros, mentions, page links and dates are filled in), so it reads as
it does in Confluence. printable() reshapes that HTML for Qt's rich-text
engine, which knows tables but not CSS boxes: panels become one-cell tables,
column layouts become table rows, task lists get check boxes. render_pdf()
then lays it out on pages, with page numbers, and needs no browser.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from . import __version__
from .client import ConfluenceClient, ConfluenceError

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
DROP = {"script", "style", "noscript", "template", "button", "input", "select", "textarea"}
DROP = DROP | {"colgroup", "col", "head", "title", "meta", "link", "svg"}
DROP_CLASSES = {"aui-icon", "expand-control-icon", "hidden", "confluence-information-macro-icon"}
KEEP_CSS = {"color", "background-color", "text-align", "text-decoration", "font-weight"}
KEEP_CSS |= {"font-style", "vertical-align"}

# Panel colours: background, border
PANELS = {
    "information": ("#deebff", "#4c9aff"),
    "info": ("#deebff", "#4c9aff"),
    "note": ("#eae6ff", "#998dd9"),
    "tip": ("#e3fcef", "#57d9a3"),
    "success": ("#e3fcef", "#57d9a3"),
    "warning": ("#fffae6", "#ffc400"),
    "error": ("#ffebe6", "#ff8f73"),
    "code": ("#f4f5f7", "#dfe1e6"),
    "panel": ("#f4f5f7", "#dfe1e6"),
}
# In the old macros, "note" is yellow and "warning" red
MACRO_PANELS = {"note": "warning", "warning": "error"}
# Status lozenges: background, text
LOZENGES = {
    "success": ("#e3fcef", "#006644"),
    "error": ("#ffebe6", "#bf2600"),
    "removed": ("#ffebe6", "#bf2600"),
    "current": ("#fffae6", "#172b4d"),
    "moved": ("#fffae6", "#172b4d"),
    "inprogress": ("#deebff", "#0747a6"),
    "complete": ("#deebff", "#0747a6"),
    "new": ("#eae6ff", "#403294"),
}
DEFAULT_LOZENGE = ("#dfe1e6", "#42526e")

STYLE_SHEET = """
body { font-family: sans-serif; font-size: 10pt; color: #172b4d; }
h1 { font-size: 20pt; } h2 { font-size: 16pt; } h3 { font-size: 13pt; }
h4, h5, h6 { font-size: 11pt; }
pre, code { font-family: monospace; font-size: 9pt; }
pre { white-space: pre-wrap; }
th { background-color: #f4f5f7; font-weight: bold; }
blockquote { color: #42526e; margin-left: 16px; }
.meta { color: #6b778c; font-size: 8pt; }
"""

PRINT_SCALE = 3  # drawings are drawn at 3x their size on the page: 288 dpi

ImageFetcher = Callable[[str, "int | None"], "tuple[str, int] | None"]


class Node:
    def __init__(self, tag: str, attrs: dict[str, str] | None = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node | str] = []

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)

    def html(self) -> str:
        if self.tag == "#text-group":  # replaces an element by its children
            return "".join(_html(c) for c in self.children)
        attrs = "".join(f' {k}="{escape(v, quote=True)}"' for k, v in self.attrs.items())
        if self.tag in VOID:
            return f"<{self.tag}{attrs}>"
        inner = "".join(_html(c) for c in self.children)
        return f"<{self.tag}{attrs}>{inner}</{self.tag}>"


def _html(child: Node | str) -> str:
    return escape(child, quote=False) if isinstance(child, str) else child.html()


class _TreeBuilder(HTMLParser):
    """HTML to a Node tree. Forgiving: a stray end tag is ignored, and one
    that skips open elements closes them."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_html(text: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(text)
    builder.close()
    return builder.root


def _css(style: str) -> dict[str, str]:
    props = {}
    for part in style.split(";"):
        name, colon, value = part.partition(":")
        if colon and value.strip():
            props[name.strip().lower()] = value.strip()
    return props


def _style(props: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in props.items())


def _box(children: list[Node | str], background: str, border: str) -> Node:
    """A full-width one-cell table: Qt draws backgrounds and borders on
    table cells, not on blocks."""
    cell = Node("td", {"bgcolor": background})
    cell.children = children
    table = Node(
        "table",
        {
            "width": "100%",
            "cellspacing": "0",
            "cellpadding": "8",
            "border": "1",
            "style": f"border-collapse: collapse; border-color: {border}; margin: 6px 0",
        },
    )
    row = Node("tr")
    row.children = [cell]
    table.children = [row]
    return table


def _panel_kind(node: Node) -> str | None:
    classes = node.classes
    for c in classes:
        if c.startswith("confluence-information-macro-") and c != "confluence-information-macro":
            kind = c.removeprefix("confluence-information-macro-")
            if kind in PANELS:
                return MACRO_PANELS.get(kind, kind)
    kind = node.attrs.get("data-panel-type")
    if kind:
        return kind if kind in PANELS else "panel"
    if "code" in classes and "panel" in classes:
        return "code"
    if "panel" in classes:
        return "panel"
    return None


class _Printable:
    def __init__(self, base: str, image: ImageFetcher):
        self.base = base
        self.image = image

    def children(self, node: Node) -> list[Node | str]:
        out: list[Node | str] = []
        for child in node.children:
            out.extend(self.convert(child))
        return out

    def convert(self, node: Node | str) -> list[Node | str]:
        """What node becomes: nothing, itself, or something else."""
        if isinstance(node, str):
            return [node]
        if node.tag in DROP or node.classes & DROP_CLASSES:
            return []
        style = _css(node.attrs.get("style", ""))
        if style.get("display", "").lower() == "none":
            return []
        if node.tag == "img":
            return self.img(node)

        kind = _panel_kind(node) if node.tag in ("div", "section", "aside") else None
        if kind:
            return [self.panel(node, kind)]
        if node.tag == "div" and "columnLayout" in node.classes:
            return self.columns(node)

        node.children = self.children(node)
        _mark_tasks(node, style)
        if node.tag == "span" and node.classes & {"status-macro", "aui-lozenge"}:
            return [self.lozenge(node)]
        _bold_headers(node, style)
        if node.tag == "a":
            self.link(node)
        if node.tag == "table":
            node.attrs = {
                "width": "100%",
                "cellspacing": "0",
                "cellpadding": "4",
                "border": "1",
                "style": "border-collapse: collapse; border-color: #c1c7d0; margin: 6px 0",
            }
            return [node]
        if node.tag in ("td", "th"):
            node.attrs = _cell_attrs(node)
        self.restyle(node, style)
        return [node]

    def panel(self, node: Node, kind: str) -> Node:
        """A panel macro (info, note, ...) as a box in its colours."""
        background, border = PANELS.get(kind, PANELS["panel"])
        if kind == "panel":  # a custom panel brings its own colours
            inner = [c for c in node.children if isinstance(c, Node)]
            for n in [node, *inner]:
                background = _css(n.attrs.get("style", "")).get("background-color", background)
        return _box(self.children(node), background, border)

    def restyle(self, node: Node, style: dict[str, str]) -> None:
        """Keep the CSS Qt can use and that can't push content off the page
        (no widths, margins or positions)."""
        kept = {k: v for k, v in style.items() if k in KEEP_CSS or k == "list-style-type"}
        node.attrs = {
            k: v
            for k, v in node.attrs.items()
            if k not in ("class", "style", "width", "height")
            and not k.startswith(("data-", "aria-", "on"))
        }
        if kept:
            node.attrs["style"] = _style(kept)

    def img(self, node: Node) -> list[Node | str]:
        alt = node.attrs.get("alt", "")
        if node.classes & {"emoticon"} or "data-emoji-id" in node.attrs:
            return [node.attrs.get("data-emoji-fallback") or alt]
        src = node.attrs.get("src") or node.attrs.get("data-image-src") or ""
        if not src or src.startswith("data:"):
            return [alt] if alt else []
        width = node.attrs.get("width", "") or _css(node.attrs.get("style", "")).get("width", "")
        match = re.match(r"\s*(\d+)(px)?\s*$", width)
        found = self.image(urljoin(self.base + "/", src), int(match[1]) if match else None)
        if not found:
            return [f"[{alt}]"] if alt else []
        name, shown = found
        return [Node("img", {"src": name, "width": str(shown), "alt": alt})]

    def link(self, node: Node) -> None:
        href = node.attrs.get("href", "")
        node.attrs = {"href": urljoin(self.base + "/", href)} if href else {}
        if href.startswith("#"):
            node.attrs = {"href": href}

    def lozenge(self, node: Node) -> Node:
        colours = DEFAULT_LOZENGE
        for c in node.classes:
            key = c.removeprefix("aui-lozenge-").replace("-", "")
            if c.startswith("aui-lozenge-") and key in LOZENGES:
                colours = LOZENGES[key]
        background, colour = colours
        span = Node(
            "span",
            {
                "style": f"background-color: {background}; color: {colour}; "
                "font-weight: bold; font-size: 8pt"
            },
        )
        span.children = [" " + node.text().strip().upper() + " "]
        return span

    def columns(self, node: Node) -> list[Node | str]:
        """A layout section: its columns side by side, as one table row."""
        cells = [c for c in node.children if isinstance(c, Node) and "cell" in c.classes]
        if not cells:
            node.children = self.children(node)
            node.attrs = {}
            return [node]
        row = Node("tr")
        for cell in cells:
            td = Node("td", {"valign": "top", "width": f"{100 // len(cells)}%"})
            td.children = self.children(cell)
            row.children.append(td)
        table = Node("table", {"width": "100%", "cellspacing": "0", "cellpadding": "6"})
        table.children = [row]
        return [table]


def _mark_tasks(node: Node, style: dict[str, str]) -> None:
    """Inline tasks get a check box in place of their list bullet."""
    if node.tag == "li" and "data-inline-task-id" in node.attrs:
        box = "☑ " if "checked" in node.classes else "☐ "
        node.children.insert(0, box)
    if node.tag in ("ul", "ol") and "inline-task-list" in node.classes:
        style["list-style-type"] = "none"


def _bold_headers(node: Node, style: dict[str, str]) -> None:
    """Expand and panel titles in bold."""
    if "expand-control-text" in node.classes or "panelHeader" in node.classes:
        node.tag = "b" if node.tag == "span" else node.tag
        style["font-weight"] = "bold"


def _cell_attrs(node: Node) -> dict[str, str]:
    """A table cell's spans, and its highlight colour if it has one."""
    colour = node.attrs.get("data-highlight-colour", "")
    keep = {k: v for k, v in node.attrs.items() if k in ("colspan", "rowspan")}
    if re.fullmatch(r"#[0-9a-fA-F]{3,6}|[a-z]+", colour):
        keep["bgcolor"] = colour
    return keep


def printable(html: str, base: str, image: ImageFetcher) -> str:
    """Confluence's export view HTML, reshaped for Qt to print. Relative links
    are made absolute against base (the site's https://host). image(url,
    width) is asked for each picture, with the width the page shows it at
    if it says; it returns the resource name and width to use, or None to
    show the picture's alt text instead."""
    root = parse_html(html)
    group = Node("#text-group")
    group.children = _Printable(base, image).children(root)
    return group.html()


def text_width(page_size) -> int:
    """How wide, in CSS pixels, the text on a page is: the page less the 2 cm
    margins QTextDocument.print_() leaves on each side."""
    from PySide6.QtGui import QPageSize

    inches = QPageSize(page_size).size(QPageSize.Unit.Inch).width()
    return int((inches - 4 / 2.54) * 96)


def default_page_size():
    """Letter in the US and Canada, A4 elsewhere."""
    from PySide6.QtCore import QLocale
    from PySide6.QtGui import QPageSize

    letter = {QLocale.Country.UnitedStates, QLocale.Country.Canada}
    if QLocale.system().territory() in letter:
        return QPageSize.PageSizeId.Letter
    return QPageSize.PageSizeId.A4


def render_pdf(title: str, body: str, images: dict, page_size=None) -> bytes:
    """Lay out HTML on pages, with numbers at the foot, as a PDF. images maps
    the names body's <img> tags use to QImages."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QUrl
    from PySide6.QtGui import QPageSize, QPdfWriter, QTextDocument

    doc = QTextDocument()
    doc.setDefaultStyleSheet(STYLE_SHEET)
    for name, image in images.items():
        doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    doc.setHtml(body)
    doc.setMetaInformation(QTextDocument.MetaInformation.DocumentTitle, title)

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setPageSize(QPageSize(page_size or default_page_size()))
    writer.setTitle(title)
    writer.setCreator(f"confluio {__version__}")
    doc.print_(writer)
    del writer  # finishes the file
    buffer.close()
    return bytes(data)


def _meta(client: ConfluenceClient, page: dict) -> str:
    url = client.page_url(page)
    parts = []
    version = page.get("version") or {}
    if version.get("number"):
        parts.append(f"Version {version['number']}")
    when = version.get("createdAt", "")
    try:
        parts.append(datetime.fromisoformat(when.replace("Z", "+00:00")).strftime("%d %b %Y"))
    except ValueError:
        pass
    link = f'<a href="{escape(url, quote=True)}">{escape(url)}</a>'
    return f'<p class="meta">{escape(" · ".join(parts + [""]))}{link}</p>'


SVG = "http://www.w3.org/2000/svg"
# Where text sits relative to y, in ems below the alphabetic baseline, for the
# dominant-baseline values Qt ignores
BASELINES = {
    "ideographic": -0.2,
    "text-after-edge": -0.2,
    "text-bottom": -0.2,
    "central": 0.35,
    "middle": 0.35,
    "hanging": 0.8,
    "text-before-edge": 0.8,
    "text-top": 0.8,
}


def _font_size(*elements) -> float:
    for element in elements:
        for text in (element.get("font-size", ""), _css(element.get("style", "")).get("font", "")):
            match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)px", text)
            if match:
                return float(match[1])
    return 16.0


def svg_for_qt(data: bytes) -> bytes:
    """An SVG drawing rewritten so Qt draws its text where it belongs.

    Qt implements SVG Tiny, where <tspan> can't be positioned: given
    <text><tspan x=".." y="..">line</tspan>...</text>, as diagramming tools
    write each line of a label, Qt draws every line at the <text>'s origin,
    on top of each other and off to one side. Each such line becomes a
    <text> of its own, at its place. Anything that isn't plain SVG text
    like that is left as it is."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return data
    parents = {child: parent for parent in root.iter() for child in parent}
    changed = False
    for text in list(root.iter(f"{{{SVG}}}text")):
        spans = list(text)
        if not _positioned_lines(text, spans):
            continue
        parent = parents[text]
        index = list(parent).index(text)
        parent.remove(text)
        x, y = text.get("x", "0"), text.get("y", "0")
        for n, span in enumerate(spans):
            x, y = span.get("x", x), span.get("y", y)
            attrs = {**text.attrib, **span.attrib}
            for name in ("dx", "dy", "dominant-baseline"):
                attrs.pop(name, None)
            shift = BASELINES.get(span.get("dominant-baseline", text.get("dominant-baseline", "")))
            line = ET.Element(text.tag, attrs)
            line.set("x", x)
            try:
                line.set("y", f"{float(y) + (shift or 0) * _font_size(span, text):g}")
            except ValueError:
                line.set("y", y)
            line.text = span.text
            parent.insert(index + n, line)
        line.tail = text.tail
        changed = True
    if not changed:
        return data
    ET.register_namespace("", SVG)
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    return ET.tostring(root)


def _positioned_lines(text, spans: list) -> bool:
    """Whether a <text> is only <tspan>s of plain text, some of them placed
    at a single x or y of their own."""
    positioned = [s for s in spans if s.get("x") is not None or s.get("y") is not None]
    return not (
        not positioned
        or (text.text or "").strip()
        or any(s.tag != f"{{{SVG}}}tspan" or len(s) or (s.tail or "").strip() for s in spans)
        or any(re.search(r"[\s,]", s.get(a, "")) for s in spans for a in ("x", "y"))
    )


def _decode(data: bytes, width: int | None, widest: int):
    """An image's picture, and the width to show it at: as the page says,
    else its own, but no wider than the page. A drawing (SVG) is drawn at
    print resolution, not its nominal size in pixels, so it stays sharp."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
    from PySide6.QtGui import QImageReader

    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    drawing = bytes(reader.format().data()).startswith(b"svg")  # empty after size()
    if drawing:
        buffer.close()
        buffer.setData(QByteArray(svg_for_qt(data)))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer, b"svg")
    natural = reader.size()  # invalid if the format doesn't say up front
    if drawing and natural.width() > 0:
        shown = min(width or natural.width(), widest)
        scale = shown * PRINT_SCALE / natural.width()
        reader.setScaledSize(QSize(round(natural.width() * scale), round(natural.height() * scale)))
        return reader.read(), shown
    picture = reader.read()
    own = round(picture.deviceIndependentSize().width())
    return picture, min(width or own or widest, widest)


@dataclass
class PagePdf:
    page: dict
    pdf: bytes
    images: int = 0  # images shown
    warnings: list[str] = field(default_factory=list)


def page_pdf(client: ConfluenceClient, page: dict, page_size=None) -> PagePdf:
    """A page from client.page_html() as a PDF, with warnings about images
    that couldn't be shown."""
    from PySide6.QtGui import QImage

    size = page_size or default_page_size()
    widest = text_width(size)
    images: dict[str, QImage] = {}
    warnings: list[str] = []

    def image(url: str, width: int | None) -> tuple[str, int] | None:
        name = urlsplit(url).path.rsplit("/", 1)[-1] or url
        try:
            data = client.fetch(url)
        except (ConfluenceError, OSError) as e:
            warnings.append(f"Couldn't fetch image {name} ({e}); its description is shown")
            return None
        picture, shown = _decode(data, width, widest)
        if picture.isNull():
            warnings.append(f"Image {name} isn't in a format that can be shown")
            return None
        key = f"confluio-image-{len(images) + 1}"
        images[key] = picture
        return key, shown

    rendered = ((page.get("body") or {}).get("export_view") or {}).get("value")
    if rendered is None:
        raise ValueError("Confluence didn't send the page's content")
    body = printable(rendered, client.base, image)
    title = page.get("title", "")
    html = f"<h1>{escape(title)}</h1>{_meta(client, page)}{body}"
    return PagePdf(page, render_pdf(title, html, images, size), len(images), warnings)
