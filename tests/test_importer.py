import json

import pytest
import responses

from confluio.client import ConfluenceClient, ConfluenceError
from confluio.importer import import_files, suggested_title

BASE = "https://acme.atlassian.net/wiki"


def client():
    return ConfluenceClient("acme", "me@example.com", "tok", sleep=lambda _: None)


@pytest.fixture
def doc(tmp_path):
    (tmp_path / "shot.png").write_bytes(b"png")
    path = tmp_path / "notes.md"
    path.write_text("﻿# Notes\n\nSee ![shot](shot.png)\n", encoding="utf-8")
    return path


def test_suggested_title_ignores_bom(doc):
    assert suggested_title(doc) == "Notes"


@responses.activate
def test_creates_page_then_uploads_images(doc):
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"id": "100", "key": "ENG"}]})
    responses.get(f"{BASE}/api/v2/pages/7", json={"id": "7", "spaceId": "100", "title": "Parent"})
    responses.post(
        f"{BASE}/api/v2/pages",
        json={"id": "42", "_links": {"base": BASE, "webui": "/spaces/ENG/pages/42/Notes"}},
    )
    responses.post(f"{BASE}/rest/api/content/42/child/attachment", json={"results": []})
    seen = []

    [result] = import_files(
        client(),
        [(doc, "Notes")],
        "ENG",
        "https://acme.atlassian.net/wiki/spaces/ENG/pages/7/Parent",
        lambda done, total: seen.append((done, total)),
    )

    created = json.loads(responses.calls[2].request.body)
    assert created["parentId"] == "7"
    assert created["title"] == "Notes"
    assert "<h1>" not in created["body"]["value"]
    assert 'ri:filename="shot.png"' in created["body"]["value"]
    assert (result.page_id, result.attachments, result.warnings, result.error) == (
        "42",
        1,
        [],
        "",
    )
    assert result.url == f"{BASE}/spaces/ENG/pages/42/Notes"
    assert seen == [(0, 2), (1, 2), (2, 2)]


@responses.activate
def test_parent_in_another_space_is_refused_before_creating(doc):
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"id": "100", "key": "ENG"}]})
    responses.get(
        f"{BASE}/api/v2/pages/7", json={"id": "7", "spaceId": "999", "title": "Elsewhere"}
    )

    confluence = client()
    with pytest.raises(ConfluenceError, match="isn't in space ENG"):
        import_files(confluence, [(doc, "Notes")], "ENG", "7")
    assert not any(c.request.method == "POST" for c in responses.calls)


@responses.activate
def test_failed_image_upload_is_a_warning(doc):
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"id": "100", "key": "ENG"}]})
    responses.post(f"{BASE}/api/v2/pages", json={"id": "42", "_links": {}})
    responses.post(
        f"{BASE}/rest/api/content/42/child/attachment", status=413, json={"message": "Too big"}
    )

    [result] = import_files(client(), [(doc, "Notes")], "ENG")

    assert result.attachments == 0
    assert result.warnings == ["Couldn't upload shot.png: 413 Too big"]


@pytest.mark.parametrize(
    "titles, message",
    [(["Notes", "  "], "b.md needs a page title"), (["Notes", "notes "], "same title")],
)
def test_bad_titles_are_refused_before_any_request(tmp_path, titles, message):
    files = []
    for name, title in zip(["a.md", "b.md"], titles, strict=True):
        (tmp_path / name).write_text("x")
        files.append((tmp_path / name, title))
    c = client()
    with pytest.raises(ValueError, match=message):
        import_files(c, files, "ENG")  # no responses mocked: any request would fail


@responses.activate
def test_batch_links_pages_and_carries_on_after_a_failure(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "index.md").write_text(
        "# Index\n\n[Setup](docs/setup.md#install) [Gone](gone.md)\n"
    )
    (tmp_path / "docs" / "setup.md").write_text("# Setup\n\nBack to [index](../index.md)\n")
    (tmp_path / "docs" / "faq.md").write_text("Questions\n")
    files = [
        (tmp_path / "index.md", "Index"),
        (tmp_path / "docs" / "faq.md", "FAQ"),
        (tmp_path / "docs" / "setup.md", "Setup"),
    ]
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"id": "100", "key": "ENG"}]})
    pages = f"{BASE}/api/v2/pages"
    responses.post(pages, json={"id": "1", "_links": {}})
    responses.post(
        pages, status=400, json={"errors": [{"title": "A page with this title already exists"}]}
    )
    responses.post(pages, json={"id": "3", "_links": {}})
    seen = []

    results = import_files(
        client(), files, "ENG", progress=lambda done, total: seen.append((done, total))
    )

    assert [(r.title, r.page_id, r.error) for r in results] == [
        ("Index", "1", ""),
        ("FAQ", "", "400 A page with this title already exists"),
        ("Setup", "3", ""),
    ]
    bodies = [json.loads(c.request.body)["body"]["value"] for c in responses.calls[1:]]
    link = '<ac:link><ri:page ri:content-title="{}" /><ac:link-body>{}</ac:link-body></ac:link>'
    assert link.format("Setup", "Setup") in bodies[0]
    assert link.format("Index", "index") in bodies[2]
    assert '<a href="gone.md">Gone</a>' in bodies[0]
    assert results[0].warnings == [
        "Link to gone.md left as is: that file isn't part of this import"
    ]
    assert seen == [(0, 3), (1, 3), (2, 3), (3, 3)]


def exported(tmp_path, version="7", site="https://acme.atlassian.net"):
    path = tmp_path / "page.md"
    path.write_bytes(
        (
            f"---\r\ntitle: Page\r\nconfluence_page_id: 42\r\nconfluence_version: {version}\r\n"
            f"confluence_url: {site}/wiki/spaces/ENG/pages/42/Page\r\n---\r\n\r\nNew text\r\n"
        ).encode()
    )
    return path


@responses.activate
def test_page_changed_since_export_is_left_alone(tmp_path):
    path = exported(tmp_path, version="5")
    responses.get(f"{BASE}/api/v2/pages/42", json={"id": "42", "version": {"number": 7}})

    [result] = import_files(client(), [(path, "Page")], targets={path: "42"})

    assert "changed in Confluence since this file was exported (version 5, now 7)" in (result.error)
    assert not any(c.request.method == "PUT" for c in responses.calls)


@responses.activate
def test_overwrite_replaces_a_changed_page_and_keeps_line_endings(tmp_path):
    path = exported(tmp_path, version="5")
    responses.get(f"{BASE}/api/v2/pages/42", json={"id": "42", "version": {"number": 7}})
    responses.put(f"{BASE}/api/v2/pages/42", json={"id": "42", "version": {"number": 8}})

    [result] = import_files(client(), [(path, "Page")], targets={path: "42"}, overwrite=True)

    assert result.error == ""
    assert json.loads(responses.calls[1].request.body)["version"]["number"] == 8
    text = path.read_bytes().decode()
    assert "confluence_version: 8\r\n" in text
    assert "\n" not in text.replace("\r\n", "")


@responses.activate
def test_file_from_another_site_is_refused(tmp_path):
    path = exported(tmp_path, site="https://other.atlassian.net")
    responses.get(f"{BASE}/api/v2/pages/42", json={"id": "42", "version": {"number": 7}})

    [result] = import_files(client(), [(path, "Page")], targets={path: "42"})

    assert "came from https://other.atlassian.net" in result.error


@responses.activate
def test_any_file_can_replace_a_page_given_its_url(doc):
    responses.get(f"{BASE}/api/v2/pages/9", json={"id": "9", "version": {"number": 3}})
    responses.put(f"{BASE}/api/v2/pages/9", json={"id": "9", "version": {"number": 4}})
    responses.get(f"{BASE}/api/v2/pages/9/attachments", json={"results": []})
    responses.put(f"{BASE}/rest/api/content/9/child/attachment", json={"results": []})

    [result] = import_files(
        client(), [(doc, "Notes")], targets={doc: f"{BASE}/spaces/ENG/pages/9/Old"}
    )

    assert (result.error, result.version, result.attachments) == ("", 4, 1)
    assert "confluence" not in doc.read_text()  # a plain file isn't changed


def test_bad_batches_are_refused_before_any_request(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("x")
    b.write_text("```{=confluence}\n<ac:structured-macro>\n```\n")
    c = client()
    with pytest.raises(ValueError, match="would update the same page"):
        import_files(c, [(a, "A"), (b, "B")], targets={a: "1", b: "1"})
    with pytest.raises(ValueError, match="b.md: the markup isn't well-formed"):
        import_files(c, [(a, "A"), (b, "B")], targets={a: "1", b: "2"})
    with pytest.raises(ValueError, match="Enter the space"):
        import_files(c, [(a, "A")])
