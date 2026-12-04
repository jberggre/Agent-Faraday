"""A live preview of a site Faraday's owner hosts on this computer, as one self-contained page.

Why a plain frame is blank (measured 2026-12-04 on the owner's web app): the page is served on its own port,
so the App is another origin, and the site rightly answers `X-Frame-Options: SAMEORIGIN` and a CSP, which makes
the browser refuse to draw it inside the App. This module reads the page over loopback, inlines its stylesheet,
script and image files, and returns plain HTML for the App's sandboxed frame (the same safe shape as a static
page preview). The site's headers are not copied, nothing but this computer is fetched, and nothing is written.
"""
from __future__ import annotations

import base64
import http.client
import mimetypes
import re
import urllib.parse
import urllib.request
from typing import Any

from . import preview as preview_mod

MAX_FILE_BYTES = 1_000_000
MAX_PAGE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 3_000_000
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None


def _local(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme == "http" and parts.hostname in LOOPBACK and parts.username is None and parts.password is None
    except ValueError:
        return False


def _get(url: str) -> tuple[bytes, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay)
    with opener.open(url, timeout=4) as reply:
        return reply.read(max(MAX_FILE_BYTES, MAX_PAGE_BYTES) + 1), reply.headers.get_content_type()


def _empty(found_reason: str, note: str) -> dict[str, Any]:
    return {"ok": True, "found": False, "reason": found_reason, "note": note, "html": "", "inlined": [], "skipped": []}


def build(url: str, *, name: str = "This site", start_hint: str = "") -> dict[str, Any]:
    """The page at `url` with its local files inlined, or why there is nothing to show."""
    if not url:
        return _empty("no_server", f"{name} has no web server running or declared, so there is no page to show. "
                      "Nothing is wrong: it is a project, not a site that serves a page.")
    if not _local(url):
        return _empty("not_local", "Only sites served on this computer are previewed here.")
    try:
        raw, _kind = _get(url)
    except (OSError, ValueError, http.client.HTTPException):
        hint = f" Start it with `{start_hint}`." if start_hint else ""
        return _empty("not_running", f"{name} is not answering at {url}.{hint}")
    if len(raw) > MAX_PAGE_BYTES:
        return _empty("too_large", f"The page at {url} is too large to preview.")
    html = raw.decode("utf-8", "replace")
    left = [MAX_TOTAL_BYTES]
    inlined: list[str] = []
    skipped: list[str] = []

    def fetch(reference: str) -> tuple[bytes, str] | None:
        absolute = urllib.parse.urljoin(url, reference.strip())
        if not _local(absolute) or urllib.parse.urlsplit(absolute).netloc != urllib.parse.urlsplit(url).netloc:
            return None
        try:
            data, kind = _get(absolute)
        except (OSError, ValueError, http.client.HTTPException):
            skipped.append(f"{reference} (not answering)")
            return None
        if len(data) > MAX_FILE_BYTES or len(data) > left[0]:
            skipped.append(f"{reference} (too large)")
            return None
        left[0] -= len(data)
        inlined.append(reference)
        return data, kind

    def link(match: re.Match[str]) -> str:
        tag = match.group(0)
        ref = preview_mod._ATTR.search(tag)
        if "stylesheet" not in tag.lower() or not ref or ref.group(1).lower() != "href":
            return tag
        got = fetch(ref.group(3))
        return f"<style>{got[0].decode('utf-8', 'replace')}</style>" if got else tag

    def script(match: re.Match[str]) -> str:
        ref = re.search(r"""\bsrc\s*=\s*(["'])(.*?)\1""", match.group(1), re.IGNORECASE | re.DOTALL)
        got = fetch(ref.group(2)) if ref else None
        if not got:
            return match.group(0)
        body = got[0].decode("utf-8", "replace").replace("</script", "<\\/script")
        kind = re.search(r"""\btype\s*=\s*(["'])(.*?)\1""", match.group(1), re.IGNORECASE)
        return f'<script{f" type={kind.group(1)}{kind.group(2)}{kind.group(1)}" if kind else ""}>{body}</script>'

    def image(match: re.Match[str]) -> str:
        got = fetch(match.group(3))
        if not got:
            return match.group(0)
        mime = got[1] if got[1] != "application/octet-stream" else (mimetypes.guess_type(match.group(3))[0] or got[1])
        return f"{match.group(1)}{match.group(2)}data:{mime};base64,{base64.b64encode(got[0]).decode('ascii')}{match.group(2)}"

    html = preview_mod._LINK.sub(link, html)
    html = preview_mod._SCRIPT.sub(script, html)
    html = preview_mod._IMG.sub(image, html)
    return {"ok": True, "found": True, "reason": "", "note": "", "html": html, "inlined": inlined, "skipped": skipped}
