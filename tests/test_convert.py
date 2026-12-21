import xml.dom.minidom
from pathlib import Path

from confluio.convert import (
    front_matter,
    page_title,
    set_front_matter,
    split_front_matter,
    to_storage,
    yaml_quote,
)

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
    assert title is None
    assert body == "body\n"
    assert split_front_matter("no front matter\n---\n") == (None, "no front matter\n---\n")


def test_leading_heading_dropped_only_when_it_is_the_title(tmp_path):
    text = "# Release notes\n\nHello\n"
    assert "<h1>" not in to_storage(text, tmp_path, "Release notes").storage
    assert "<h1>Release notes</h1>" in to_storage(text, tmp_path, "Something else").storage
    exported = "---\nconfluence_page_id: 1\n---\n" + text  # the page's own heading
    assert "<h1>Release notes</h1>" in to_storage(exported, tmp_path, "Release notes").storage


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


def test_front_matter_values_and_setting_them():
    text = "---\r\ntitle: 'It''s \"here\"'\r\nconfluence_version: 3\r\n---\r\nbody\r\n"
    assert front_matter(text) == {"title": 'It\'s "here"', "confluence_version": "3"}
    tricky = 'a "b" \\ c: #d'
    assert front_matter(f"---\ntitle: {yaml_quote(tricky)}\n---\n") == {"title": tricky}

    updated = set_front_matter(text, {"confluence_version": "4", "confluence_page_id": "9"})
    assert updated == (
        "---\r\ntitle: 'It''s \"here\"'\r\nconfluence_version: 4\r\nconfluence_page_id: 9\r\n"
        "---\r\nbody\r\n"
    )
    assert set_front_matter("body\n", {"a": "1"}) == "---\na: 1\n---\nbody\n"


def test_raw_confluence_markup_passes_through(tmp_path):
    text = (
        'Ask `<ac:link><ri:user ri:account-id="1" /></ac:link>`{=confluence} now, '
        "not `code`\\{=confluence}\n\n"
        '```{=confluence}\n<ac:structured-macro ac:name="info"><ac:rich-text-body>\n```\n\n'
        "Inside\n\n"
        "```{=confluence}\n</ac:rich-text-body></ac:structured-macro>\n```\n"
    )
    storage = to_storage(text, tmp_path).storage
    well_formed(storage)
    assert '<p>Ask <ac:link><ri:user ri:account-id="1" /></ac:link> now' in storage
    assert "<code>code</code>{=confluence}" in storage
    assert (
        '<ac:structured-macro ac:name="info"><ac:rich-text-body>\n<p>Inside</p>\n'
        "</ac:rich-text-body></ac:structured-macro>"
    ) in storage


def test_page_links_image_attributes_and_task_lists(tmp_path):
    (tmp_path / "a.png").write_bytes(b"png")
    text = (
        "[Setup](<confluence-page:ENG:Setup%3A guide#Install>) [](<confluence-page:Home>)\n\n"
        '![shot](a.png){width=400 layout="align-start"}\n\n'
        "- [ ] Write it\n- [x] Ship *it*\n\n* [ ] not\n* a task list\n"
    )
    storage = to_storage(text, tmp_path).storage
    well_formed(storage)
    assert (
        '<ac:link ac:anchor="Install"><ri:page ri:content-title="Setup: guide" '
        'ri:space-key="ENG" /><ac:link-body>Setup</ac:link-body></ac:link>'
    ) in storage
    assert '<ac:link><ri:page ri:content-title="Home" /></ac:link>' in storage
    assert '<ac:image ac:alt="shot" ac:width="400" ac:layout="align-start">' in storage
    assert (
        "<ac:task-list>\n<ac:task><ac:task-id>1</ac:task-id><ac:task-status>incomplete"
        "</ac:task-status><ac:task-body>Write it</ac:task-body></ac:task>\n<ac:task>"
        "<ac:task-id>2</ac:task-id><ac:task-status>complete</ac:task-status>"
        "<ac:task-body>Ship <em>it</em></ac:task-body></ac:task>\n</ac:task-list>"
    ) in storage
    assert "<li>[ ] not</li>" in storage
