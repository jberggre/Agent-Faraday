"""Reading the web for a run: one page or one search, from the host, public addresses only."""

from __future__ import annotations

import html.parser
import http.client
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .tools_base import ToolContext, ToolResult, _bounded, _fail

WEB_FETCH_BYTES = 400_000


class _TextOnly(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        del attrs
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _public_host(url: str, allow_private: bool) -> str:
    """'' when the URL may be fetched; otherwise why not.

    Every address the host resolves to must be public: loopback, private,
    link-local (cloud metadata), CGNAT, multicast and reserved ranges are
    refused, so a fetch cannot reach the owner's own services.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "url must be http(s)"
    if allow_private:
        return ""
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        return f"cannot resolve {parsed.hostname}: {exc}"
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if _private(address):
            return f"{parsed.hostname} resolves to a private address ({address}); refused"
    return ""


def _private(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or address in ipaddress.ip_network("100.64.0.0/10")
    )


def _check_peer(sock: socket.socket | None, host: str) -> None:
    """Refuse a connection whose peer is private, whatever DNS said earlier.

    `_public_host` resolves the name once; the connection resolves it again.
    A rebinding name can answer public first and loopback second, so the
    address actually connected to is checked too.
    """
    if sock is None:
        raise OSError("no socket after connect")
    peer = sock.getpeername()[0]
    address = ipaddress.ip_address(str(peer).split("%", 1)[0])
    if _private(address):
        sock.close()
        raise OSError(f"{host} connected to a private address ({address}); refused")


class _PeerCheckedHTTP(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        _check_peer(self.sock, self.host)


class _PeerCheckedHTTPS(http.client.HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        _check_peer(self.sock, self.host)


class _PeerCheckedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PeerCheckedHTTP, req)


class _PeerCheckedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PeerCheckedHTTPS, req, context=self._context)


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private: bool) -> None:
        super().__init__()
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        why = _public_host(newurl, self.allow_private)
        if why:
            raise urllib.error.URLError(f"redirect refused: {why}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _web_fetch(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    url = str(args.get("url") or "").strip()
    allow_private = bool(
        ((ctx.cfg.get("workbench") or {}).get("runtime") or {}).get("web_fetch_allow_private")
    )
    why = _public_host(url, allow_private)
    if why:
        return _fail(why)
    opener = _opener(allow_private)
    request = urllib.request.Request(url, headers={"User-Agent": "faraday-workbench/1"})
    try:
        with opener.open(request, timeout=min(ctx.timeout_s, 30.0)) as response:
            raw = response.read(WEB_FETCH_BYTES + 1)
            kind = response.headers.get("Content-Type", "")
            charset = response.headers.get_content_charset() or "utf-8"
            final_url = response.geturl()
    except (OSError, ValueError) as exc:
        return _fail(f"fetch failed: {exc}")
    clipped = len(raw) > WEB_FETCH_BYTES
    try:
        body = raw[:WEB_FETCH_BYTES].decode(charset, errors="replace")
    except LookupError:
        body = raw[:WEB_FETCH_BYTES].decode("utf-8", errors="replace")
    if "html" in kind:
        parser = _TextOnly()
        parser.feed(body)
        body = "".join(parser.parts)
        body = re.sub(r"[ \t]+", " ", body)
        body = re.sub(r"\n\s*\n+", "\n\n", body).strip()
    bounded, truncated = _bounded(body, ctx.max_output)
    return ToolResult(
        True,
        output=bounded,
        truncated=truncated or clipped,
        data={"url": url, "final_url": final_url, "content_type": kind},
    )


def _opener(allow_private: bool) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = [_CheckedRedirects(allow_private)]
    if not allow_private:
        # No environment proxy (its address is the peer) and every connection,
        # redirects included, checks the address it actually reached.
        handlers += [
            urllib.request.ProxyHandler({}),
            _PeerCheckedHTTPHandler(),
            _PeerCheckedHTTPSHandler(),
        ]
    return urllib.request.build_opener(*handlers)


SEARCH_URL = "https://html.duckduckgo.com/html/?q="
_RESULT = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S
)


def _search_target(href: str) -> str:
    """DuckDuckGo wraps results in /l/?uddg=<url>; return the real address."""
    parsed = urllib.parse.urlparse(href if "//" in href else "https://x" + href)
    wrapped = urllib.parse.parse_qs(parsed.query).get("uddg")
    return wrapped[0] if wrapped else href


SEARCH_REFUSED = (
    "Web search is refusing automated use (it asked for a human check), so do not use it again in this "
    "run: carry on from what you know, or use web_fetch on an address the owner gives."
)
_ROBOT_WORDS = ("complete the following challenge", "anomaly-modal", "bots use duckduckgo")


def _web_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return _fail("query is required")
    if ctx.refused.get("web_search"):
        return _fail(ctx.refused["web_search"])
    limit = max(1, min(int(args.get("limit") or 8), 20))
    request = urllib.request.Request(
        SEARCH_URL + urllib.parse.quote_plus(query),
        headers={"User-Agent": "faraday-workbench/1"},
    )
    try:
        with _opener(False).open(request, timeout=min(ctx.timeout_s, 30.0)) as response:
            body = response.read(WEB_FETCH_BYTES).decode("utf-8", errors="replace")
            status = int(getattr(response, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        if exc.code in (202, 403, 418, 429):
            ctx.refused["web_search"] = SEARCH_REFUSED
            return _fail(SEARCH_REFUSED)
        return _fail(f"search failed: {exc}")
    except (OSError, ValueError) as exc:
        return _fail(f"search failed: {exc}")
    lowered = body.lower()
    if not _RESULT.search(body) and (status == 202 or any(word in lowered for word in _ROBOT_WORDS)):
        ctx.refused["web_search"] = SEARCH_REFUSED
        return _fail(SEARCH_REFUSED)
    rows = []
    for href, title in _RESULT.findall(body):
        url = _search_target(html.unescape(href))
        if not url.startswith(("http://", "https://")):
            continue
        rows.append((re.sub(r"<[^>]+>", "", html.unescape(title)).strip(), url))
        if len(rows) >= limit:
            break
    if not rows:
        return _fail("search returned no results")
    return ToolResult(
        True,
        output="\n".join(f"{n}. {t}\n   {u}" for n, (t, u) in enumerate(rows, 1)),
        data={"query": query, "results": [{"title": t, "url": u} for t, u in rows]},
    )
