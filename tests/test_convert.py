import xml.dom.minidom
from pathlib import Path

from confluio.convert import page_title, split_front_matter, to_storage

NS = 'xmlns:ac="ac" xmlns:ri="ri"'


def well_formed(storage: str) -> None:
    """Confluence rejects a page whose storage format isn't well-formed XML."""
    xml.dom.minidom.parseString(f"<root {NS}>{storage}</root>")


def test_title_from_front_matter_then_heading_then_fallback():
    assert page_title('---\ntitle: "From FM"\nx: 1\n---\n# Heading\n', "file") == "From FM"
    assert page_title("# The *Heading*\n\nbody", "file") == "The Heading"
    assert page_title("intro\n\n# Not first\n", "file") == "file"


def test_front_matter_is_stripped():
    title, body = split_front_matter("---\ntags: [a]\n---\nbody\n")
    assert title is None and body == "body\n"
    assert split_front_matter("no front matter\n---\n") == (None, "no front matter\n---\n")


def test_leading_heading_dropped_only_when_it_is_the_title(tmp_path):
    text = "# Release notes\n\nHello\n"
    assert "<h1>" not in to_storage(text, tmp_path, "Release notes").storage
    assert "<h1>Release notes</h1>" in to_storage(text, tmp_path, "Something else").storage


def test_code_fence_becomes_code_macro(tmp_path):
    storage = to_storage("```sh\necho ']]>' && x <y>\n```\n", tmp_path).storage
    well_formed(storage)
    assert '<ac:parameter ac:name="language">bash</ac:parameter>' in storage
    # the CDATA terminator inside the code is split, not lost
    assert "<![CDATA[echo ']]]]><![CDATA[>' && x <y>]]>" in storage


def test_indented_code_has_no_language(tmp_path):
    storage = to_storage("    plain code\n", tmp_path).storage
    assert '<ac:structured-macro ac:name="code"><ac:plain-text-body>' in storage


def test_raw_html_and_tables_stay_well_formed(tmp_path):
    text = "<div>raw<br></div>\n\nline  \nbreak\n\n| a | b |\n|--:|---|\n| 1 & 2 | ~~x~~ |\n"
    storage = to_storage(text, tmp_path).storage
    well_formed(storage)
    assert "&lt;div&gt;" in storage
    assert "<br />" in storage
    assert '<td style="text-align:right">1 &amp; 2</td>' in storage
    assert "<s>x</s>" in storage


def test_images(tmp_path: Path):
    (tmp_path / "img").mkdir()
    (tmp_path / "img" / "a b.png").write_bytes(b"png")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "a b.png").write_bytes(b"png2")
    text = (
        "![Diagram](img/a%20b.png) ![again](img/a%20b.png) ![clash](other/a%20b.png)\n"
        "![remote](https://example.com/x.png?a=1&b=2) ![gone](nope.png)\n"
        "![inline](data:image/png;base64,xx)\n"
    )
    result = to_storage(text, tmp_path)
    well_formed(result.storage)
    assert [(a.path.parent.name, a.filename) for a in result.attachments] == [
        ("img", "a b.png"),
        ("other", "2-a b.png"),
    ]
    assert '<ac:image ac:alt="Diagram"><ri:attachment ri:filename="a b.png" /></ac:image>' in (
        result.storage
    )
    assert result.storage.count('ri:filename="a b.png"') == 2
    assert '<ri:url ri:value="https://example.com/x.png?a=1&amp;b=2" />' in result.storage
    assert "[missing image: nope.png]" in result.storage
    assert len(result.warnings) == 2


def test_links_to_batch_files_become_page_links(tmp_path):
    other = tmp_path / "other page.md"
    text = "[Other](other%20page.md#part) [web](https://x.y/a.md) [same](#top) [loose](loose.md)\n"
    result = to_storage(text, tmp_path, pages={other.resolve(): "Other & more"})
    well_formed(result.storage)
    assert (
        '<ac:link><ri:page ri:content-title="Other &amp; more" />'
        "<ac:link-body>Other</ac:link-body></ac:link>"
    ) in result.storage
    assert '<a href="https://x.y/a.md">web</a>' in result.storage
    assert '<a href="#top">same</a>' in result.storage
    assert result.warnings == ["Link to loose.md left as is: that file isn't part of this import"]
