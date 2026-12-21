import json

import pytest
import responses

from confluio.client import ConfluenceClient, ConfluenceError, normalise_site, parse_page_id

BASE = "https://acme.atlassian.net/wiki"


def client():
    return ConfluenceClient("acme", "me@example.com", "tok", sleep=lambda _: None)


@pytest.mark.parametrize(
    "given",
    [
        "acme",
        "acme.atlassian.net",
        "https://acme.atlassian.net/",
        " acme ",
        "https://acme.atlassian.net/wiki/spaces/ENG/overview",
        "acme/wiki",
    ],
)
def test_normalise_site(given):
    assert normalise_site(given) == "https://acme.atlassian.net"


def test_normalise_site_rejects_empty():
    with pytest.raises(ValueError):
        normalise_site("  ")


@pytest.mark.parametrize(
    "given, expected",
    [
        ("", ""),
        ("123", "123"),
        (" https://acme.atlassian.net/wiki/spaces/ENG/pages/98765/My+Page ", "98765"),
        ("https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=555", "555"),
    ],
)
def test_parse_page_id(given, expected):
    assert parse_page_id(given) == expected


def test_parse_page_id_rejects_other_text():
    with pytest.raises(ValueError):
        parse_page_id("My Page")


@responses.activate
def test_spaces_follow_next_links():
    responses.get(
        f"{BASE}/api/v2/spaces",
        json={
            "results": [{"key": "A"}],
            "_links": {"next": "/wiki/api/v2/spaces?cursor=c2&limit=250"},
        },
    )
    responses.get(f"{BASE}/api/v2/spaces", json={"results": [{"key": "B"}], "_links": {}})

    assert [s["key"] for s in client().spaces()] == ["A", "B"]
    assert "cursor=c2" in responses.calls[1].request.url


@responses.activate
def test_space_by_key_missing():
    responses.get(f"{BASE}/api/v2/spaces", json={"results": []})
    c = client()
    with pytest.raises(ConfluenceError, match="No space with key NOPE"):
        c.space_by_key("NOPE")


@responses.activate
def test_create_page_body_and_url():
    responses.post(
        f"{BASE}/api/v2/pages",
        json={"id": "42", "_links": {"base": BASE, "webui": "/spaces/ENG/pages/42/T"}},
    )
    c = client()
    page = c.create_page("100", "T", "<p>x</p>", parent_id="7")

    sent = json.loads(responses.calls[0].request.body)
    assert sent == {
        "spaceId": "100",
        "status": "current",
        "title": "T",
        "body": {"representation": "storage", "value": "<p>x</p>"},
        "parentId": "7",
    }
    assert c.page_url(page) == f"{BASE}/spaces/ENG/pages/42/T"
    assert c.page_url({"id": "9"}) == f"{BASE}/pages/viewpage.action?pageId=9"


@responses.activate
def test_v2_error_message_is_surfaced():
    responses.post(
        f"{BASE}/api/v2/pages",
        status=400,
        json={
            "errors": [
                {
                    "status": 400,
                    "code": "BAD_REQUEST",
                    "title": "A page with this title already exists",
                }
            ]
        },
    )
    c = client()
    with pytest.raises(ConfluenceError, match="400 A page with this title already exists"):
        c.create_page("1", "T", "")


@responses.activate
def test_upload_retries_after_429_with_the_same_bytes(tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(b"PNGDATA")
    url = f"{BASE}/rest/api/content/42/child/attachment"
    responses.post(url, status=429, headers={"Retry-After": "0"})
    responses.post(url, json={"results": [{"id": "att1"}]})

    client().upload_attachment("42", image, "a.png")

    assert len(responses.calls) == 2
    for call in responses.calls:
        assert call.request.headers["X-Atlassian-Token"] == "no-check"
        assert b"PNGDATA" in call.request.body
        assert b'filename="a.png"' in call.request.body


@responses.activate
def test_auth_failure():
    responses.get(f"{BASE}/rest/api/user/current", status=401)
    c = client()
    with pytest.raises(ConfluenceError, match="Authentication failed"):
        c.myself()


@responses.activate
def test_update_page_sends_the_next_version():
    responses.put(f"{BASE}/api/v2/pages/42", json={"id": "42", "version": {"number": 8}})

    client().update_page("42", "T", "<p>x</p>", 8, "why")

    assert json.loads(responses.calls[0].request.body) == {
        "id": "42",
        "status": "current",
        "title": "T",
        "body": {"representation": "storage", "value": "<p>x</p>"},
        "version": {"number": 8, "message": "why"},
    }


@responses.activate
def test_page_body_and_attachment_download():
    responses.get(f"{BASE}/api/v2/pages/42", json={"id": "42"})
    responses.get(
        f"{BASE}/api/v2/pages/42/attachments",
        json={
            "results": [{"title": "a.png", "downloadLink": "/download/attachments/42/a.png?v=1"}]
        },
    )
    responses.get(f"{BASE}/download/attachments/42/a.png", body=b"PNG")
    c = client()

    c.page("42", body=True)
    [attachment] = c.attachments("42")

    assert "body-format=storage" in responses.calls[0].request.url
    assert c.download(attachment) == b"PNG"
    assert responses.calls[2].request.url.endswith("/download/attachments/42/a.png?v=1")


@responses.activate
def test_replacing_an_attachment_uses_put(tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(b"PNG")
    responses.put(f"{BASE}/rest/api/content/42/child/attachment", json={"results": []})

    client().upload_attachment("42", image, "a.png", replace=True)

    assert responses.calls[0].request.method == "PUT"


@responses.activate
def test_page_html_falls_back_to_v1():
    responses.get(f"{BASE}/api/v2/pages/42", status=400, json={"errors": [{"title": "bad"}]})
    responses.get(
        f"{BASE}/rest/api/content/42",
        json={
            "id": "42",
            "title": "T",
            "version": {"number": 3, "when": "2026-12-01T10:00:00.000Z"},
            "body": {"export_view": {"value": "<p>x</p>"}},
        },
    )

    page = client().page_html("42")

    assert page["version"] == {"number": 3, "createdAt": "2026-12-01T10:00:00.000Z"}
    assert page["body"]["export_view"]["value"] == "<p>x</p>"
    assert "expand=body.export_view" in responses.calls[1].request.url


@responses.activate
def test_fetch_sends_the_token_to_this_site_only():
    responses.get(f"{BASE}/download/a.png", body=b"A")
    responses.get("https://cdn.example/b.png", body=b"B")

    assert client().fetch(f"{BASE}/download/a.png") == b"A"
    assert client().fetch("https://cdn.example/b.png") == b"B"
    assert "Authorization" in responses.calls[0].request.headers
    assert "Authorization" not in responses.calls[1].request.headers
    c = client()
    with pytest.raises(ConfluenceError):
        c.fetch("file:///etc/passwd")


@responses.activate
def test_fetch_gets_attachments_through_the_rest_api():
    responses.get(
        f"{BASE}/api/v2/pages/42/attachments",
        json={
            "results": [
                {
                    "title": "a b.svg",
                    "downloadLink": "/rest/api/content/42/child/attachment/1/download",
                }
            ]
        },
    )
    responses.get(f"{BASE}/rest/api/content/42/child/attachment/1/download", body=b"<svg/>")
    c = client()

    url = f"{BASE}/download/attachments/42/a%20b.svg?version=1&api=v2"
    assert c.fetch(url) == b"<svg/>"
    assert c.fetch(url.replace("attachments", "thumbnails")) == b"<svg/>"
    assert len([r for r in responses.calls if "attachments?" in r.request.url]) == 1  # cached
    with pytest.raises(ConfluenceError, match="gone.png isn't attached to page 42"):
        c.fetch(f"{BASE}/download/attachments/42/gone.png")


@responses.activate
def test_page_by_title_asks_the_space():
    responses.get(
        f"{BASE}/api/v2/spaces/7/pages",
        json={"results": [{"id": "5", "title": "Plan"}]},
        match=[responses.matchers.query_param_matcher({"title": "Plan", "limit": "1"})],
    )
    responses.get(f"{BASE}/api/v2/spaces/8/pages", json={"results": []})
    assert client().page_by_title("7", "Plan")["id"] == "5"
    assert client().page_by_title("8", "Plan") is None
