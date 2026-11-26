"""Read and write Confluence storage format as XML.

Storage format is XHTML with Confluence's own elements (ac:..., ri:...) and
no namespace declarations, and it may use HTML named entities such as
&nbsp; that plain XML doesn't know. parse() copes with both.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from html.entities import html5

NAMESPACES = {
    "ac": "http://atlassian.com/content",
    "ri": "http://atlassian.com/resource/identifier",
    "at": "http://atlassian.com/template",
}
_PREFIXES = {uri: prefix for prefix, uri in NAMESPACES.items()}
_DECLARATIONS = " ".join(f'xmlns:{p}="{uri}"' for p, uri in NAMESPACES.items())

# Elements whose text Confluence keeps in a CDATA section
CDATA_ELEMENTS = {"ac:plain-text-body", "ac:plain-text-link-body"}

_CDATA_SECTION = re.compile(r"(<!\[CDATA\[.*?\]\]>)", re.DOTALL)
_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]*);")
_XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


def cdata(text: str) -> str:
    # "]]>" would end the section early, so split it across two sections
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _numeric_entities(storage: str) -> str:
    """Replace HTML named entities with numeric ones, outside CDATA sections."""

    def replace(match: re.Match) -> str:
        name = match.group(1)
        chars = html5.get(name + ";")
        if name in _XML_ENTITIES or chars is None:
            return match.group(0)
        return "".join(f"&#{ord(c)};" for c in chars)

    parts = _CDATA_SECTION.split(storage)
    return "".join(p if i % 2 else _ENTITY.sub(replace, p) for i, p in enumerate(parts))


def parse(storage: str) -> ET.Element:
    """The storage format as the children of one root element. Raises
    ValueError if it isn't well-formed, which Confluence would also refuse."""
    try:
        return ET.fromstring(f"<root {_DECLARATIONS}>{_numeric_entities(storage)}</root>")
    except ET.ParseError as e:
        raise ValueError(f"the markup isn't well-formed XML ({e})") from e


def qname(name: str) -> str:
    """'{http://atlassian.com/content}link' -> 'ac:link'."""
    if name.startswith("{"):
        uri, local = name[1:].split("}", 1)
        return f"{_PREFIXES.get(uri, uri)}:{local}"
    return name


def attr(el: ET.Element, name: str, default: str = "") -> str:
    """An attribute by its prefixed name, e.g. attr(el, 'ac:name')."""
    prefix, _, local = name.rpartition(":")
    key = f"{{{NAMESPACES[prefix]}}}{local}" if prefix else local
    return el.get(key, default)


def attrs(el: ET.Element) -> dict[str, str]:
    """Every attribute, by prefixed name."""
    return {qname(k): v for k, v in el.attrib.items()}


def items(el: ET.Element) -> Iterator[str | ET.Element]:
    """An element's content in document order: text and child elements."""
    if el.text:
        yield el.text
    for child in el:
        yield child
        if child.tail:
            yield child.tail


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attr(value: str) -> str:
    return escape(value).replace('"', "&quot;").replace("\n", "&#10;")


def open_tag(el: ET.Element) -> str:
    attributes = "".join(f' {k}="{_escape_attr(v)}"' for k, v in attrs(el).items())
    return f"<{qname(el.tag)}{attributes}>"


def close_tag(el: ET.Element) -> str:
    return f"</{qname(el.tag)}>"


def to_xml(el: ET.Element) -> str:
    """An element (without its tail) back as storage format."""
    name = qname(el.tag)
    if name in CDATA_ELEMENTS:
        inner = cdata(el.text or "") if el.text else ""
    else:
        inner = "".join(
            escape(item) if isinstance(item, str) else to_xml(item) for item in items(el)
        )
    if not inner:
        return open_tag(el)[:-1] + " />"
    return f"{open_tag(el)}{inner}{close_tag(el)}"


def plain_text(storage: str) -> str:
    """The page's text without whitespace, which markup moves around: to
    check two versions of a page say the same."""
    return "".join("".join(parse(storage).itertext()).split())
