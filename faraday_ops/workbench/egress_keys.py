"""A key the owner lends to one site, added outside the sandbox so a command never holds it.

A command asks for `http://the.site/path` through the proxy. The proxy sends that request on over https to the site it
resolved and checked, with the key's header in place of any the command sent. Only exact sites, only over https, only
the methods and paths the owner named, and never to another site: a redirect is handed back, not followed.
"""
from __future__ import annotations

import base64
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .egress_rules import EgressError, rule

_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}")
_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_DEFAULT_METHODS = ("GET", "HEAD", "POST")
_NOT_A_KEY_HEADER = frozenset(
    {"host", "connection", "content-length", "transfer-encoding", "te", "trailer", "upgrade", "expect", "accept-encoding"}
)
# What a command may not send to a site that gets a key: another identity, or how the connection itself works.
_DROPPED = frozenset(
    {
        "host", "connection", "keep-alive", "proxy-connection", "proxy-authorization", "proxy-authenticate", "te",
        "trailer", "upgrade", "expect", "accept-encoding", "content-length", "authorization", "cookie", "x-api-key",
        "api-key", "apikey", "x-auth-token", "x-goog-api-key", "x-amz-security-token", "forwarded", "x-forwarded-host",
        "x-http-method-override", "x-http-method", "x-method-override", "x-original-url", "x-rewrite-url",
    }
)
MIN_KEY = 8
MAX_KEY = 4096
MAX_HEADERS = 64
MAX_PATH = 2048


class BadRequest(Exception):
    def __init__(self, reason: str, status: str = "400 Bad Request") -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class Key:
    """One site's key as the owner set it up. `value` is empty until it is loaded on the host."""

    host: str
    secret: str
    header: str = "Authorization"
    form: str = "Bearer {key}"
    methods: tuple[str, ...] = _DEFAULT_METHODS
    paths: tuple[str, ...] = ("/",)
    value: str = ""

    def __repr__(self) -> str:  # a key must not reach a log through a debug print
        return f"Key(host={self.host!r}, secret={self.secret!r})"

    def words(self) -> str:
        where = "" if self.paths == ("/",) else f" under {', '.join(self.paths)}"
        return f"your key {self.secret} for {self.host} ({', '.join(self.methods)}{where})"


def parse(raw: Any) -> dict[str, Key]:
    """The owner's `workbench.egress.keys`. Anything wrong is an error for all of it."""
    if raw in (None, {}):
        return {}
    if not isinstance(raw, Mapping):
        raise EgressError("workbench.egress.keys must be a mapping of site to settings")
    found: dict[str, Key] = {}
    for site, node in raw.items():
        made = rule(str(site))
        if made.port != 443:
            raise EgressError(f"a key for {made.host} is sent over https only")
        if not isinstance(node, Mapping):
            raise EgressError(f"the key for {made.host} must name its secret")
        unknown = set(node) - {"secret", "header", "format", "methods", "paths"}
        if unknown:
            raise EgressError(f"the key for {made.host} has an unknown setting: {sorted(map(str, unknown))[0]}")
        secret, header, form = node.get("secret"), node.get("header", "Authorization"), node.get("format", "Bearer {key}")
        if not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", secret):
            raise EgressError(f"the key for {made.host} must name a secret, such as EXAMPLE_API_KEY")
        if not isinstance(header, str) or not _TOKEN.fullmatch(header) or header.lower() in _NOT_A_KEY_HEADER:
            raise EgressError(f"the key for {made.host} names a header it cannot use")
        if not isinstance(form, str) or form.count("{key}") != 1 or len(form) > 100 or not re.fullmatch(r"[\x20-\x7e]+", form):
            raise EgressError(f"the key for {made.host} needs a format with {{key}} in it once")
        methods, paths = node.get("methods", list(_DEFAULT_METHODS)), node.get("paths", ["/"])
        if not isinstance(methods, list) or not methods or any(m not in _METHODS for m in methods):
            raise EgressError(f"methods for {made.host} must be some of {', '.join(_METHODS)}")
        if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not _plain_path(p) for p in paths):
            raise EgressError(f"paths for {made.host} must be plain paths that start with /")
        found[made.host] = Key(made.host, secret, header, form, tuple(methods), tuple(paths))
    return found


def loaded(keys: Iterable[Key], secrets: Mapping[str, str]) -> dict[str, Key]:
    """The same keys with their values. A missing or odd value is an error that never shows it."""
    ready: dict[str, Key] = {}
    for key in keys:
        value = secrets.get(key.secret, "")
        if not value:
            raise EgressError(f"{key.secret} is not in your secrets file, so there is no key for {key.host}")
        if not MIN_KEY <= len(value) <= MAX_KEY or not re.fullmatch(r"[\x21-\x7e]+", value):
            raise EgressError(f"{key.secret} is not usable as a key: 8 or more plain characters without spaces")
        ready[key.host] = Key(key.host, key.secret, key.header, key.form, key.methods, key.paths, value)
    return ready


def _plain_path(path: str) -> bool:
    """A path with one meaning: no dots, escapes or doubled slashes that two readers could resolve differently."""
    return (
        re.fullmatch(r"/[A-Za-z0-9._~!$&'()*+,;=:@/-]*", path) is not None
        and "//" not in path
        and not any(part in (".", "..") for part in path.split("/"))
        and len(path) <= MAX_PATH
    )


def _allowed_path(key: Key, path: str) -> bool:
    if key.paths == ("/",):
        return True
    if not _plain_path(path):
        return False
    return any(path == own or path.startswith(own if own.endswith("/") else own + "/") for own in key.paths)


@dataclass(frozen=True)
class Request:
    key: Key
    head: bytes
    body_bytes: int


def request(head: bytes, keys: Mapping[str, Key]) -> Request:
    """The request to send on for a plain-http proxy request, or BadRequest. Strict: one way to read it, or none."""
    if b"\x00" in head or any(b"\r" in line or b"\n" in line for line in head.split(b"\r\n")):
        raise BadRequest("malformed request")
    try:
        lines = head.decode("ascii").split("\r\n")
    except UnicodeDecodeError:
        raise BadRequest("malformed request") from None
    parts = lines[0].split(" ")
    if len(parts) != 3 or parts[2] not in ("HTTP/1.1", "HTTP/1.0"):
        raise BadRequest("malformed request")
    method, target, _version = parts
    if not target.startswith("http://"):
        raise BadRequest("malformed target")
    place, slash, rest = target[len("http://"):].partition("/")
    path = slash + rest if slash else "/"
    if "?" in place or "#" in target or "@" in place or not re.fullmatch(r"[\x21-\x7e]+", path) or len(path) > MAX_PATH:
        raise BadRequest("malformed target")
    try:
        named = rule(place.removesuffix(":80"))
    except EgressError:
        raise BadRequest("malformed target") from None
    key = keys.get(named.host)
    if key is None or named.port != 443:
        raise BadRequest(
            f"{named.host} has no key set up, so it is reached over https only", "405 Method Not Allowed"
        )
    if method not in key.methods:
        raise BadRequest(f"{method[:10]} is not allowed with the key for {key.host}", "403 Forbidden")
    if not _allowed_path(key, path.split("?", 1)[0]):
        raise BadRequest(f"that path is not allowed with the key for {key.host}", "403 Forbidden")
    if len(lines) - 1 > MAX_HEADERS:
        raise BadRequest("too many headers")
    kept: list[str] = []
    length: int | None = None
    named_hop: set[str] = set()
    fields: list[tuple[str, str]] = []
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if not colon or not _TOKEN.fullmatch(name) or not re.fullmatch(r"[\x20-\x7e\t]*", value):
            raise BadRequest("malformed header")
        fields.append((name, value.strip()))
    for name, value in fields:
        lower = name.lower()
        if lower == "transfer-encoding":
            raise BadRequest("send a body with Content-Length", "411 Length Required")
        if lower == "content-length":
            if length is not None or not re.fullmatch(r"[0-9]{1,10}", value):
                raise BadRequest("malformed header")
            length = int(value)
        if lower == "connection":
            named_hop.update(part.strip().lower() for part in value.split(","))
    for name, value in fields:
        lower = name.lower()
        # A header the command hides behind Connection is dropped too, but it cannot drop the key's own.
        if lower in _DROPPED or lower in named_hop or lower == key.header.lower() or "_" in name:
            continue
        kept.append(f"{name}: {value}")
    out = [
        f"{method} {path} HTTP/1.1", f"Host: {key.host}", *kept, f"{key.header}: {key.form.replace('{key}', key.value)}",
        "Accept-Encoding: identity", "Connection: close",
    ]
    if length is not None:
        out.append(f"Content-Length: {length}")
    return Request(key, ("\r\n".join(out) + "\r\n\r\n").encode("ascii"), length or 0)


class Scrub:
    """Blanks a key out of what a site sends back, across reads, without changing any length.

    Any case, and the two forms an echo commonly takes (percent-encoded, base64). Not every form there could be.
    """

    def __init__(self, key: Key) -> None:
        raw = key.value.encode("ascii")
        forms = {raw, quote(key.value, safe="").encode("ascii"), base64.b64encode(raw), base64.urlsafe_b64encode(raw)}
        self._forms = sorted((form.lower() for form in forms), key=len, reverse=True)
        self._find = re.compile(b"|".join(re.escape(form) for form in self._forms), re.I)
        self._held = b""

    def feed(self, data: bytes, *, end: bool = False) -> bytes:
        whole = self._find.sub(lambda match: b"*" * len(match[0]), self._held + data)
        self._held = b""
        if end:
            return whole
        # Hold back only an end that could be the start of the key, so a stream is not delayed.
        low = whole[-len(self._forms[0]):].lower()
        for size in range(len(low), 0, -1):
            if any(size < len(form) and form.startswith(low[-size:]) for form in self._forms):
                self._held = whole[-size:]
                return whole[:-size]
        return whole


def packed(head: bytes) -> bool:
    """Is this answer compressed, so that a key inside it could not be seen?"""
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() in (b"content-encoding", b"transfer-encoding"):
            if any(part.strip().lower() not in (b"", b"identity", b"chunked") for part in value.split(b",")):
                return True
    return False
