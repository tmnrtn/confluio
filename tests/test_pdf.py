import re
import zlib

import responses

from confluio.client import ConfluenceClient
from confluio.exporter import export_pages
from confluio.pdf import parse_html, printable, svg_for_qt

BASE = "https://acme.atlassian.net/wiki"
SITE = "https://acme.atlassian.net"


def client():
    return ConfluenceClient("acme", "me@example.com", "tok", sleep=lambda _: None)


def convert(html, image=lambda url, width: None):
    return printable(html, SITE, image)


def test_parse_html_copes_with_void_and_stray_tags():
    root = parse_html("<p>a<br>b</span><img src=x>c</p><p>d")
    assert root.children[0].html() == '<p>a<br>b<img src="x">c</p>'
    assert root.children[1].html() == "<p>d</p>"


def test_text_and_attributes_are_escaped():
    assert convert('<p title="&quot;">1 &lt; 2 &amp; <b>x</b></p>') == (
        '<p title="&quot;">1 &lt; 2 &amp; <b>x</b></p>'
    )


def test_scripts_icons_and_hidden_parts_are_dropped():
    html = (
        "<script>alert(1)</script><style>p{}</style>"
        '<p><span class="aui-icon aui-iconfont-info"> </span>kept'
        '<span style="display: none">gone</span></p>'
    )
    assert convert(html) == "<p>kept</p>"


def test_information_macros_become_coloured_boxes():
    html = (
        '<div class="confluence-information-macro confluence-information-macro-warning">'
        '<span class="aui-icon confluence-information-macro-icon"></span>'
        '<div class="confluence-information-macro-body"><p>Careful</p></div></div>'
    )
    out = convert(html)
    # the old "warning" macro is red
    assert out.startswith('<table width="100%"')
    assert '<td bgcolor="#ffebe6"><div><p>Careful</p></div></td>' in out


def test_custom_panel_keeps_its_colour():
    html = (
        '<div class="panel" style="background-color: #ABF5D1; width: 900px">'
        '<div class="panelHeader"><b>Title</b></div>'
        '<div class="panelContent" style="background-color: #E3FCEF"><p>Body</p></div></div>'
    )
    out = convert(html)
    assert '<td bgcolor="#E3FCEF">' in out
    assert '<div style="font-weight: bold"><b>Title</b></div>' in out
    assert "900px" not in out


def test_code_block_is_boxed_and_keeps_its_text():
    html = (
        '<div class="code panel pdl"><div class="codeContent panelContent pdl">'
        '<pre class="syntaxhighlighter-pre" data-syntaxhighlighter-params="brush: py">'
        "if a &lt; b:\n    pass</pre></div></div>"
    )
    out = convert(html)
    assert 'bgcolor="#f4f5f7"' in out
    assert "<pre>if a &lt; b:\n    pass</pre>" in out


def test_task_lists_get_check_boxes():
    html = (
        '<ul class="inline-task-list" data-inline-tasks-content-id="1">'
        '<li class="checked" data-inline-task-id="1">Done</li>'
        '<li data-inline-task-id="2">To do</li></ul>'
    )
    assert convert(html) == (
        '<ul style="list-style-type: none"><li>☑ Done</li><li>☐ To do</li></ul>'
    )


def test_status_lozenge():
    out = convert('<span class="status-macro aui-lozenge aui-lozenge-success">done</span>')
    assert "background-color: #e3fcef; color: #006644" in out
    assert "\u00a0DONE\u00a0" in out


def test_column_layout_becomes_a_table_row():
    html = (
        '<div class="columnLayout two-equal">'
        '<div class="cell normal"><div class="innerCell"><p>Left</p></div></div>'
        '<div class="cell normal"><div class="innerCell"><p>Right</p></div></div></div>'
    )
    out = convert(html)
    assert out.count('<td valign="top" width="50%">') == 2
    assert out.index("Left") < out.index("Right")


def test_tables_fit_the_page_and_keep_highlights():
    html = (
        '<table class="confluenceTable" data-table-width="1800">'
        '<colgroup><col style="width: 900px">'
        '</colgroup><tbody><tr><td class="highlight-#deebff" data-highlight-colour="#deebff" '
        'colspan="2" style="width: 900px">a</td></tr></tbody></table>'
    )
    out = convert(html)
    assert out.startswith('<table width="100%" cellspacing="0" cellpadding="4" border="1"')
    assert "<colgroup" not in out
    assert "900px" not in out
    assert '<td colspan="2" bgcolor="#deebff">a</td>' in out


def test_links_are_made_absolute():
    out = convert('<a href="/wiki/spaces/ENG/pages/1" data-linked-resource-id="1">Page</a>')
    assert out == f'<a href="{SITE}/wiki/spaces/ENG/pages/1">Page</a>'
    assert convert('<a href="#Section">here</a>') == '<a href="#Section">here</a>'


def test_images_are_fetched_and_emoticons_become_text():
    asked = []

    def image(url, width):
        asked.append((url, width))
        return None if "gone" in url else ("confluio-image-1", 300)

    html = (
        '<img class="emoticon emoticon-tick" data-emoji-fallback="✓" alt="(tick)" src="/e.svg">'
        '<img class="confluence-embedded-image" width="400" '
        'src="/wiki/download/attachments/1/a.png?version=1&amp;api=v2">'
        '<img src="https://elsewhere.example/gone.png" alt="Diagram">'
    )
    out = convert(html, image)
    assert asked == [
        (f"{SITE}/wiki/download/attachments/1/a.png?version=1&api=v2", 400),
        ("https://elsewhere.example/gone.png", None),
    ]
    assert out == '✓<img src="confluio-image-1" width="300" alt="">[Diagram]'


def _png() -> bytes:
    """A 2000x100 white PNG."""

    def chunk(kind, data):
        body = kind + data
        return len(data).to_bytes(4, "big") + body + zlib.crc32(body).to_bytes(4, "big")

    header = (2000).to_bytes(4, "big") + (100).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0])
    rows = b"".join(b"\x00" + b"\xff" * 2000 for _ in range(100))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@responses.activate
def test_export_writes_a_pdf(qapp, tmp_path):
    responses.get(
        f"{BASE}/api/v2/pages/42",
        match=[responses.matchers.query_param_matcher({"body-format": "export_view"})],
        json={
            "id": "42",
            "title": "Release plan",
            "version": {"number": 7, "createdAt": "2026-12-01T10:00:00.000Z"},
            "body": {
                "export_view": {
                    "value": '<p>Hello</p><img src="/wiki/download/attachments/42/a.png">'
                    '<img src="https://elsewhere.example/b.png" alt="Diagram">'
                }
            },
            "_links": {"base": BASE, "webui": "/spaces/ENG/pages/42/Release"},
        },
    )
    # the page links /wiki/download/..., which refuses API tokens: the file
    # comes through the REST API instead
    responses.get(
        f"{BASE}/api/v2/pages/42/attachments",
        json={"results": [{"title": "a.png", "downloadLink": "/rest/api/content/42/a/download"}]},
    )
    responses.get(f"{BASE}/rest/api/content/42/a/download", body=_png())
    responses.get("https://elsewhere.example/b.png", status=404)

    [result] = export_pages(client(), ["42"], tmp_path, pdf=True)

    assert result.error == ""
    assert result.path == tmp_path / "Release plan.pdf"
    data = result.path.read_bytes()
    assert data.startswith(b"%PDF")
    assert re.search(rb"/Title \(\xfe\xff\x00R\x00e\x00l", data)  # UTF-16 "Rel..."
    assert result.images == 1
    assert result.warnings == [
        "Couldn't fetch image b.png (404 Not Found); its description is shown"
    ]
    # the API token goes to the Confluence site only
    auth = {c.request.url: "Authorization" in c.request.headers for c in responses.calls}
    assert auth[f"{BASE}/rest/api/content/42/a/download"]
    assert not auth["https://elsewhere.example/b.png"]


@responses.activate
def test_pdf_export_leaves_an_existing_file_alone(qapp, tmp_path):
    responses.get(
        f"{BASE}/api/v2/pages/42",
        json={"id": "42", "title": "Notes", "version": {"number": 1}, "body": {}},
    )
    (tmp_path / "Notes.pdf").write_bytes(b"old")

    [result] = export_pages(client(), ["42"], tmp_path, pdf=True)

    assert "Notes.pdf is already in the folder" in result.error
    assert (tmp_path / "Notes.pdf").read_bytes() == b"old"


def test_svg_lines_are_placed_where_qt_can_draw_them():
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">'
        b'<text transform="translate(100, 20)" font-size="20px" fill="#333">'
        b'<tspan x="-90" y="10" dominant-baseline="ideographic">First line</tspan>'
        b'<tspan x="-90" y="34" dominant-baseline="ideographic">Second &amp; last</tspan>'
        b'</text><text x="5" y="90">plain</text></svg>'
    )
    out = svg_for_qt(svg).decode()
    assert "<tspan" not in out
    assert (
        '<text transform="translate(100, 20)" font-size="20px" fill="#333" x="-90" y="6">'
        "First line</text>"
    ) in out
    assert 'x="-90" y="30">Second &amp; last</text>' in out
    assert '<text x="5" y="90">plain</text>' in out
    assert out.index("First") < out.index("Second") < out.index("plain")


def test_svg_left_alone_when_nothing_needs_moving():
    plain = b'<svg xmlns="http://www.w3.org/2000/svg"><text x="1" y="2">a</text></svg>'
    assert svg_for_qt(plain) == plain
    assert svg_for_qt(b"not xml <") == b"not xml <"
    per_glyph = (
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<text><tspan x="1 2" y="3">ab</tspan></text></svg>'
    )
    assert svg_for_qt(per_glyph) == per_glyph


def test_svg_is_drawn_at_print_resolution(qapp):
    from confluio.pdf import _decode

    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
        b'<rect width="100" height="50" fill="red"/></svg>'
    )
    picture, shown = _decode(svg, 200, 642)
    assert shown == 200
    assert (picture.width(), picture.height()) == (600, 300)  # 3x, for print
    picture, shown = _decode(_png(), None, 642)
    assert (picture.width(), shown) == (2000, 642)  # a photo shrinks to fit the page
