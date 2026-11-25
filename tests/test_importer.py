import json

import pytest
import responses

from confluio.client import ConfluenceClient, ConfluenceError
from confluio.importer import import_markdown, suggested_title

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

    result = import_markdown(
        client(),
        doc,
        "ENG",
        "Notes",
        "https://acme.atlassian.net/wiki/spaces/ENG/pages/7/Parent",
        lambda done, total: seen.append((done, total)),
    )

    created = json.loads(responses.calls[2].request.body)
    assert created["parentId"] == "7"
    assert created["title"] == "Notes"
    assert "<h1>" not in created["body"]["value"]
    assert 'ri:filename="shot.png"' in created["body"]["value"]
    assert (result.page_id, result.attachments, result.warnings) == ("42", 1, [])
    assert result.url == f"{BASE}/spaces/ENG/pages/42/Notes"
    assert seen == [(0, 2), (1, 2), (2, 2)]


@responses.activate
def test_parent_in_another_space_is_refused_before_creating(doc):
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"id": "100", "key": "ENG"}]})
    responses.get(
        f"{BASE}/api/v2/pages/7", json={"id": "7", "spaceId": "999", "title": "Elsewhere"}
    )

    with pytest.raises(ConfluenceError, match="isn't in space ENG"):
        import_markdown(client(), doc, "ENG", "Notes", "7")
    assert not any(c.request.method == "POST" for c in responses.calls)


@responses.activate
def test_failed_image_upload_is_a_warning(doc):
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"id": "100", "key": "ENG"}]})
    responses.post(f"{BASE}/api/v2/pages", json={"id": "42", "_links": {}})
    responses.post(
        f"{BASE}/rest/api/content/42/child/attachment", status=413, json={"message": "Too big"}
    )

    result = import_markdown(client(), doc, "ENG", "Notes")

    assert result.attachments == 0
    assert result.warnings == ["Couldn't upload shot.png: 413 Too big"]


def test_title_required(doc):
    with pytest.raises(ValueError):
        import_markdown(client(), doc, "ENG", "  ")
