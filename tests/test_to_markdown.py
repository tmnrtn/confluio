import pytest

from confluio.convert import to_storage
from confluio.storage import parse, to_xml
from confluio.to_markdown import to_markdown


def canonical(storage: str) -> str:
    """Storage format with the whitespace between elements and the
    attributes Confluence regenerates taken out, to compare two pages."""
    root = parse(storage)
    for task in root.iter("{http://atlassian.com/content}task"):
        for task_id in task.findall("{http://atlassian.com/content}task-id"):
            task.remove(task_id)  # Confluence numbers tasks itself
    for el in root.iter():
        for key in [k for k in el.attrib if k.endswith("macro-id")]:
            del el.attrib[key]
        el.text = el.text.strip() or None if el.text else None
        el.tail = el.tail.strip() or None if el.tail else None
    return "".join(to_xml(child) for child in root)


def round_trip(storage: str, tmp_path) -> tuple[str, str]:
    markdown = to_markdown(storage).markdown
    return markdown, to_storage(markdown, tmp_path).storage


# Pages that should come back exactly as they were
LOSSLESS = [
    "<h2>Title</h2><p>Plain <strong>bold</strong> <em>it</em> <s>gone</s> <code>x</code>.</p>",
    '<ul><li>one</li><li>two<ul><li>nested</li></ul></li></ul><ol start="3"><li>3</li></ol>',
    "<ul><li>a</li></ul><ul><li>b</li></ul><ol><li>c</li></ol><ol><li>d</li></ol>",
    "<blockquote><p>quoted</p></blockquote><hr />",
    '<p>A <a href="https://e.com/a(b)?q=1&amp;r=2">link</a> and <a href="https://e.com">'
    "https://e.com</a>.</p>",
    '<p><ac:link><ri:page ri:content-title="Q: 50% #1?" ri:space-key="ENG" /><ac:link-body>'
    'see <em>it</em></ac:link-body></ac:link> <ac:link ac:anchor="x"><ri:page '
    'ri:content-title="Home" /></ac:link></p>',
    '<ac:structured-macro ac:name="code"><ac:parameter ac:name="language">python'
    "</ac:parameter><ac:plain-text-body><![CDATA[x = '```'\n\nif a < b: pass]]>"
    "</ac:plain-text-body></ac:structured-macro>",
    # what Markdown can't say is kept raw, with the content between still Markdown
    '<ac:structured-macro ac:name="info" ac:macro-id="m1"><ac:parameter ac:name="title">'
    "Note</ac:parameter><ac:rich-text-body><p>Panel <strong>text</strong> by <ac:link>"
    '<ri:user ri:account-id="557058:x" /></ac:link></p><ul><li>item</li></ul>'
    "</ac:rich-text-body></ac:structured-macro>",
    '<ac:layout><ac:layout-section ac:type="two_equal"><ac:layout-cell><p>left</p>'
    "</ac:layout-cell><ac:layout-cell><p>right</p></ac:layout-cell></ac:layout-section>"
    "</ac:layout>",
    '<p>A <span style="color: red;">red <em>word</em></span>, <u>under</u>, '
    '<ac:emoticon ac:name="smile" /> and <ac:structured-macro ac:name="status">'
    '<ac:parameter ac:name="title">DONE</ac:parameter></ac:structured-macro>.</p>',
    '<table><tbody><tr><td rowspan="2"><p>merged</p></td><td><p>x</p></td></tr>'
    "<tr><td><p>y</p></td></tr></tbody></table>",
    "<p>Markdown-ish text: 1. * _x_ [y] &lt;z&gt; `q` ~~s~~ {=confluence} &amp;amp; \\ "
    "a|b</p><p># not a heading</p><p>2) nor a list<br />- or this</p>",
    "<p><strong>Note:</strong>tight, foo<strong>(bar)</strong>baz, <strong>a</strong>"
    "<strong>b</strong></p>",
    "<ac:task-list><ac:task><ac:task-status>incomplete</ac:task-status><ac:task-body>Do "
    '<time datetime="2026-12-01" /></ac:task-body></ac:task><ac:task><ac:task-status>'
    "complete</ac:task-status><ac:task-body>Done</ac:task-body></ac:task></ac:task-list>",
    '<div class="box"><p>in a div</p></div><h3>Issue #</h3>',
]


@pytest.mark.parametrize("storage", LOSSLESS)
def test_round_trip_keeps_the_page(storage, tmp_path):
    markdown, again = round_trip(storage, tmp_path)
    assert canonical(again) == canonical(storage), markdown


def test_markdown_reads_naturally():
    storage = (
        '<ac:structured-macro ac:name="info"><ac:rich-text-body><p>Panel <strong>text'
        "</strong></p></ac:rich-text-body></ac:structured-macro>"
        '<table><colgroup><col style="width: 20px;" /></colgroup><tbody><tr><th><p>Name</p>'
        '</th><th style="text-align: right;"><p>A | B</p></th></tr><tr><td><p><code>x|y</code>'
        '</p></td><td style="text-align: right;"><p>2</p></td></tr></tbody></table>'
        "<ac:task-list><ac:task><ac:task-status>complete</ac:task-status><ac:task-body>Done"
        "</ac:task-body></ac:task></ac:task-list><ul><li>after</li></ul>"
        '<p><ac:image ac:width="400" ac:alt="Shot"><ri:attachment ri:filename="a b.png" '
        'ri:version-at-save="1" /></ac:image></p>'
    )
    exported = to_markdown(storage, {"a b.png": "Page.assets/a b.png"})
    assert exported.markdown == (
        "```{=confluence}\n"
        '<ac:structured-macro ac:name="info">\n<ac:rich-text-body>\n'
        "```\n\n"
        "Panel **text**\n\n"
        "```{=confluence}\n"
        "</ac:rich-text-body>\n</ac:structured-macro>\n"
        "```\n\n"
        "| Name | A \\| B |\n"
        "| --- | ---: |\n"
        "| `x\\|y` | 2 |\n\n"
        "- [x] Done\n\n"
        "* after\n\n"
        "![Shot](Page.assets/a%20b.png){width=400}\n"
    )
    assert exported.images == ["a b.png"]
    assert exported.raw == 2


def test_image_not_saved_locally_stays_confluence_markup(tmp_path):
    storage = '<p><ac:image><ri:attachment ri:filename="x.png" /></ac:image></p>'
    assert to_markdown(storage).images == ["x.png"]  # None: all available
    exported = to_markdown(storage, {})
    assert exported.markdown == (
        '`<ac:image><ri:attachment ri:filename="x.png" /></ac:image>`{=confluence}\n'
    )
    assert to_storage(exported.markdown, tmp_path).storage.strip() == f"<p>{storage[3:-4]}</p>"


def test_html_entities_and_empty_page():
    assert to_markdown("<p>a&nbsp;b &mdash; &lt;c&gt;</p>").markdown == "a\xa0b — \\<c>\n"
    assert to_markdown("").markdown == ""
    assert to_markdown("<p />").markdown == ""
    with pytest.raises(ValueError, match="well-formed"):
        to_markdown("<p>unclosed")
