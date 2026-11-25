"""Minimal Confluence Cloud REST client using basic auth (email + API token).

Pages and spaces use REST v2; attachments still need v1, which v2 has no
upload endpoint to replace.
"""

from __future__ import annotations

import mimetypes
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import requests

SPACES_PAGE_SIZE = 250  # v2's maximum


class ConfluenceError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def normalise_site(site: str) -> str:
    """Accept 'acme', 'acme.atlassian.net' or a full URL (even one copied from
    a page, ending in /wiki/...); return 'https://host'."""
    site = site.strip()
    host = site.split("://", 1)[-1].split("/")[0]
    if not host:
        raise ValueError("Confluence site is required")
    if "." not in host:
        host = f"{host}.atlassian.net"
    scheme = site.split("://", 1)[0] if "://" in site else "https"
    return f"{scheme}://{host}"


def parse_page_id(text: str) -> str:
    """A page id from an id or a page URL ('.../pages/123456/Title' or
    '...?pageId=123456'). Empty text gives ''."""
    text = text.strip()
    if not text or text.isdigit():
        return text
    match = re.search(r"/pages/(\d+)", text) or re.search(r"[?&]pageId=(\d+)", text)
    if not match:
        raise ValueError(f"Not a page id or page URL: {text}")
    return match.group(1)


def _error_text(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:500] or resp.reason
    if isinstance(body.get("errors"), list):  # v2
        parts = [e.get("title") or e.get("detail") or e.get("code", "") for e in body["errors"]]
        return "; ".join(p for p in parts if p) or resp.reason
    return body.get("message") or resp.reason  # v1


def _raise_for(resp: requests.Response) -> None:
    if resp.status_code == 401:
        raise ConfluenceError("Authentication failed: check the email and API token", 401)
    if resp.status_code == 403:
        raise ConfluenceError(f"Permission denied: {_error_text(resp)}", 403)
    if not resp.ok:
        raise ConfluenceError(f"{resp.status_code} {_error_text(resp)}", resp.status_code)


class ConfluenceClient:
    def __init__(
        self,
        site: str,
        email: str,
        token: str,
        session: requests.Session | None = None,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base = normalise_site(site)
        self.session = session or requests.Session()
        self.session.auth = (email, token)
        self.session.headers.update({"Accept": "application/json"})
        self.max_retries = max_retries
        self._sleep = sleep

    def _send(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        """Send a request to a path under /wiki/, backing off and retrying while
        Confluence rate-limits (429)."""
        url = f"{self.base}/wiki/{path.lstrip('/').removeprefix('wiki/')}"
        for attempt in range(self.max_retries + 1):
            resp = self.session.request(method, url, timeout=60, **kwargs)
            if resp.status_code != 429 or attempt == self.max_retries:
                return resp
            self._sleep(float(resp.headers.get("Retry-After", 2**attempt)))
        raise AssertionError("unreachable")

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = self._send(method, path, **kwargs)
        _raise_for(resp)
        return resp.json() if resp.content else None

    def myself(self) -> dict:
        return self._request("GET", "rest/api/user/current")

    def spaces(self) -> Iterator[dict]:
        """Every space the user can see, following the cursor links."""
        path: str | None = f"api/v2/spaces?limit={SPACES_PAGE_SIZE}&status=current"
        while path:
            page = self._request("GET", path)
            yield from page.get("results", [])
            path = (page.get("_links") or {}).get("next")

    def space_by_key(self, key: str) -> dict:
        found = self._request("GET", "api/v2/spaces", params={"keys": key}).get("results", [])
        if not found:
            raise ConfluenceError(f"No space with key {key}, or you can't see it")
        return found[0]

    def page(self, page_id: str) -> dict:
        return self._request("GET", f"api/v2/pages/{page_id}")

    def create_page(self, space_id: str, title: str, storage: str, parent_id: str = "") -> dict:
        body: dict[str, Any] = {
            "spaceId": space_id,
            "status": "current",
            "title": title,
            "body": {"representation": "storage", "value": storage},
        }
        if parent_id:
            body["parentId"] = parent_id
        return self._request("POST", "api/v2/pages", json=body)

    def upload_attachment(self, page_id: str, path: Path, filename: str) -> dict:
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        # read up front: a 429 retry has to send the same bytes again
        content = path.read_bytes()
        return self._request(
            "POST",
            f"rest/api/content/{page_id}/child/attachment",
            headers={"X-Atlassian-Token": "no-check"},
            files={"file": (filename, content, mime)},
            data={"minorEdit": "true"},
        )

    def page_url(self, page: dict) -> str:
        links = page.get("_links") or {}
        base = links.get("base") or f"{self.base}/wiki"
        webui = links.get("webui")
        return f"{base}{webui}" if webui else f"{base}/pages/viewpage.action?pageId={page['id']}"
