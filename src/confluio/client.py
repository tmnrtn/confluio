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
from urllib.parse import unquote, urlsplit

import requests

PAGE_SIZE = 250  # v2's maximum

# How a page links an attachment (or a thumbnail of it): page id, file name
_DOWNLOAD_PATH = re.compile(r"/wiki/download/(?:attachments|thumbnails)/(\d+)/([^/]+)")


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
        self._attachments: dict[str, dict[str, dict]] = {}  # by page id, then file name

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

    def _paged(self, path: str | None) -> Iterator[dict]:
        """Every result of a v2 list, following the cursor links."""
        while path:
            page = self._request("GET", path)
            yield from page.get("results", [])
            path = (page.get("_links") or {}).get("next")

    def spaces(self) -> Iterator[dict]:
        """Every space the user can see."""
        return self._paged(f"api/v2/spaces?limit={PAGE_SIZE}&status=current")

    def space_by_key(self, key: str) -> dict:
        found = self._request("GET", "api/v2/spaces", params={"keys": key}).get("results", [])
        if not found:
            raise ConfluenceError(f"No space with key {key}, or you can't see it")
        return found[0]

    def page(self, page_id: str, body: bool = False) -> dict:
        """A page; with body, its content too, in page["body"]["storage"]["value"]."""
        params = {"body-format": "storage"} if body else None
        return self._request("GET", f"api/v2/pages/{page_id}", params=params)

    def page_by_title(self, space_id: str, title: str) -> dict | None:
        """The page with this title in a space, or None."""
        found = self._request(
            "GET", f"api/v2/spaces/{space_id}/pages", params={"title": title, "limit": 1}
        ).get("results", [])
        return found[0] if found else None

    def page_html(self, page_id: str) -> dict:
        """A page with its content as Confluence renders it for export (macros,
        mentions and links filled in), in page["body"]["export_view"]["value"]."""
        try:
            return self._request(
                "GET", f"api/v2/pages/{page_id}", params={"body-format": "export_view"}
            )
        except ConfluenceError as e:
            if e.status != 400:
                raise
        # a site whose v2 API doesn't offer the format: v1 does, in the same shape
        page = self._request(
            "GET", f"rest/api/content/{page_id}", params={"expand": "body.export_view,version"}
        )
        page["version"] = {
            "number": page.get("version", {}).get("number"),
            "createdAt": page.get("version", {}).get("when", ""),
        }
        return page

    def fetch(self, url: str) -> bytes:
        """A file the page shows, from a URL. Signed in on this site; any other
        site is asked without the credentials, which are only for this one.

        Pages link their attachments as /wiki/download/attachments/<page>/<file>,
        which is for browsers: it refuses an API token (401). Those are
        downloaded through the REST API instead."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise ConfluenceError(f"Can't fetch {url}")
        if f"{parts.scheme}://{parts.netloc}" != self.base:
            resp = requests.get(url, timeout=60)
            _raise_for(resp)
            return resp.content
        match = _DOWNLOAD_PATH.fullmatch(parts.path)
        if match:
            page_id, filename = match[1], unquote(match[2])
            if page_id not in self._attachments:
                self._attachments[page_id] = {a.get("title"): a for a in self.attachments(page_id)}
            attachment = self._attachments[page_id].get(filename)
            if attachment is None:
                raise ConfluenceError(f"{filename} isn't attached to page {page_id}")
            return self.download(attachment)
        resp = self._send("GET", url.removeprefix(self.base))
        _raise_for(resp)
        return resp.content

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

    def update_page(
        self, page_id: str, title: str, storage: str, version: int, message: str = ""
    ) -> dict:
        """Replace a page's title and content. version is the new version's
        number, one more than the current one; Confluence refuses (409) if
        the page has moved on meanwhile."""
        body = {
            "id": page_id,
            "status": "current",
            "title": title,
            "body": {"representation": "storage", "value": storage},
            "version": {"number": version, "message": message},
        }
        return self._request("PUT", f"api/v2/pages/{page_id}", json=body)

    def attachments(self, page_id: str) -> Iterator[dict]:
        return self._paged(f"api/v2/pages/{page_id}/attachments?limit={PAGE_SIZE}")

    def download(self, attachment: dict) -> bytes:
        """An attachment's file, from its downloadLink (relative to /wiki)."""
        resp = self._send("GET", attachment["downloadLink"])
        _raise_for(resp)
        return resp.content

    def upload_attachment(
        self, page_id: str, path: Path, filename: str, replace: bool = False
    ) -> dict:
        """Attach a file to a page. replace allows a file of the same name
        already there, which gets a new version; otherwise that's refused."""
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        # read up front: a 429 retry has to send the same bytes again
        content = path.read_bytes()
        return self._request(
            "PUT" if replace else "POST",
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
