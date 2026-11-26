import json

import responses

from confluio.client import ConfluenceClient
from confluio.exporter import export_pages, safe_filename
from confluio.importer import import_files

BASE = "https://acme.atlassian.net/wiki"
STORAGE = (
    "<p>Hello <strong>world</strong></p>"
    '<ac:structured-macro ac:name="info"><ac:rich-text-body><p>Careful</p>'
    "</ac:rich-text-body></ac:structured-macro>"
    '<p><ac:image ac:width="300"><ri:attachment ri:filename="shot.png" /></ac:image>'
    '<ac:image><ri:attachment ri:filename="gone.png" /></ac:image></p>'
)


def client():
    return ConfluenceClient("acme", "me@example.com", "tok", sleep=lambda _: None)


def mock_page(version=7, title='Release: "Q4" plan'):
    responses.get(
        f"{BASE}/api/v2/pages/42",
        json={
            "id": "42",
            "title": title,
            "spaceId": "100",
            "version": {"number": version},
            "body": {"storage": {"value": STORAGE}},
            "_links": {"base": BASE, "webui": "/spaces/ENG/pages/42/Release"},
        },
    )


def test_safe_filename():
    assert safe_filename('Release: "Q4" plan?') == "Release- -Q4- plan-"
    assert safe_filename("con.txt") == "con_.txt"
    assert safe_filename("...") == ""
    assert safe_filename("a" * 200 + ".png") == "a" * 116 + ".png"


@responses.activate
def test_export_writes_markdown_and_images(tmp_path):
    mock_page()
    responses.get(
        f"{BASE}/api/v2/pages/42/attachments",
        json={"results": [{"title": "shot.png", "downloadLink": "/download/attachments/42/s"}]},
    )
    responses.get(f"{BASE}/download/attachments/42/s", body=b"PNG")
    seen = []

    [result] = export_pages(
        client(),
        [f"{BASE}/spaces/ENG/pages/42/Release"],
        tmp_path,
        progress=lambda done, total: seen.append((done, total)),
    )

    assert result.error == ""
    assert result.path == tmp_path / "Release- -Q4- plan.md"
    assert (tmp_path / "Release- -Q4- plan.assets" / "shot.png").read_bytes() == b"PNG"
    assert result.path.read_text() == (
        "---\n"
        'title: "Release: \\"Q4\\" plan"\n'
        "confluence_page_id: 42\n"
        "confluence_version: 7\n"
        f"confluence_url: {BASE}/spaces/ENG/pages/42/Release\n"
        "---\n\n"
        "Hello **world**\n\n"
        "```{=confluence}\n"
        '<ac:structured-macro ac:name="info">\n<ac:rich-text-body>\n'
        "```\n\n"
        "Careful\n\n"
        "```{=confluence}\n"
        "</ac:rich-text-body>\n</ac:structured-macro>\n"
        "```\n\n"
        "![](Release-%20-Q4-%20plan.assets/shot.png){width=300}"
        '`<ac:image><ri:attachment ri:filename="gone.png" /></ac:image>`{=confluence}\n'
    )
    assert (result.images, result.raw) == (1, 3)
    assert result.warnings == ["Image gone.png isn't attached to the page; left as is"]
    assert seen == [(0, 1), (1, 1)]


@responses.activate
def test_export_leaves_an_existing_file_alone(tmp_path):
    mock_page(title="Notes")
    (tmp_path / "Notes.md").write_text("my edits")

    [result] = export_pages(client(), ["42", "not a page"], tmp_path)[:1]

    assert "Notes.md is already in the folder" in result.error
    assert (tmp_path / "Notes.md").read_text() == "my edits"


@responses.activate
def test_exported_file_updates_its_page_and_records_the_version(tmp_path):
    mock_page(title="Notes")
    responses.get(
        f"{BASE}/api/v2/pages/42/attachments",
        json={"results": [{"title": "shot.png", "fileSize": 3, "downloadLink": "/d/s"}]},
    )
    responses.get(f"{BASE}/d/s", body=b"PNG")
    [exported] = export_pages(client(), ["42"], tmp_path)
    path = exported.path
    path.write_text(path.read_text().replace("Hello", "Goodbye"))
    responses.put(
        f"{BASE}/api/v2/pages/42",
        json={"id": "42", "version": {"number": 8}, "_links": {"base": BASE, "webui": "/p/42"}},
    )

    [result] = import_files(client(), [(path, "Notes")], targets={path: "42"})

    assert (result.error, result.updated, result.version) == ("", True, 8)
    [put] = [c for c in responses.calls if c.request.method == "PUT"]
    sent = json.loads(put.request.body)
    assert sent["version"]["number"] == 8
    assert sent["body"]["value"].startswith("<p>Goodbye <strong>world</strong></p>")
    assert '<ac:structured-macro ac:name="info">' in sent["body"]["value"]
    assert result.attachments == 0  # shot.png is unchanged: same name and size
    assert "confluence_version: 8\n" in path.read_text()
    assert f"confluence_url: {BASE}/p/42\n" in path.read_text()
