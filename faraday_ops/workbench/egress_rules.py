"""Host allow-list, address checks, and TLS ClientHello SNI parsing for egress rules.

Nothing uses this module yet; it is step 1 of the egress proxy design.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import ipaddress
import re
import socket
import unicodedata

_MAX_HOST_INPUT = 2048
_MAX_HOST_ASCII = 253
_MAX_LABEL_LEN = 63
_MAX_ADDRESSES = 16
_MAX_CLIENT_HELLO_BYTES = 16384

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_NAT64_NET = ipaddress.IPv6Network("64:ff9b::/96")

_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f-\x9f]")
_LABEL_CHARS_RE = re.compile(r"^[a-z0-9-]+$")
_ALL_DIGITS_RE = re.compile(r"^[0-9]+$")
_HEX_LABEL_RE = re.compile(r"^0x[0-9a-f]+$")
_FORBIDDEN_HOST_CHARS = frozenset("/\\?#@:[]*")

_RESERVED_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home",
    ".corp",
    ".intranet",
    ".private",
    ".test",
    ".invalid",
    ".example",
    ".onion",
    ".home.arpa",
)

_PUBLIC_SUFFIXES: frozenset[str] = frozenset(
    {
        "com",
        "org",
        "net",
        "io",
        "dev",
        "app",
        "co",
        "gov",
        "edu",
        "uk",
        "co.uk",
        "com.au",
        "github.io",
        "pages.dev",
        "vercel.app",
        "netlify.app",
        "herokuapp.com",
        "workers.dev",
        "web.app",
        "firebaseapp.com",
        "amazonaws.com",
        "cloudfront.net",
        "azurewebsites.net",
        "blogspot.com",
    }
)


class EgressError(ValueError):
    """A validation or resolution error message safe to show the owner."""


@dataclass(frozen=True)
class Rule:
    """An allowed outbound destination host (or single-label wildcard) and port."""

    host: str
    port: int = 443


def _has_control_or_space(text: str) -> bool:
    if _CONTROL_OR_SPACE_RE.search(text):
        return True
    return any(unicodedata.category(ch).startswith("C") for ch in text)


def _looks_like_ip(host: str) -> bool:
    """Return True when host looks like an IP literal in any common spelling."""
    if not host or len(host) > _MAX_HOST_INPUT:
        return False
    candidate = host
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    candidate_no_zone = candidate.split("%", 1)[0]
    try:
        ipaddress.ip_address(candidate_no_zone)
        return True
    except ValueError:
        pass

    if not _has_control_or_space(candidate) and not any(c in _FORBIDDEN_HOST_CHARS for c in candidate):
        lowered = candidate.lower()
        if lowered.endswith("."):
            lowered = lowered[:-1]
        try:
            ascii_candidate = lowered.encode("idna").decode("ascii").lower()
        except UnicodeError:
            ascii_candidate = lowered
    else:
        ascii_candidate = candidate.lower()

    if ascii_candidate.endswith("."):
        ascii_candidate = ascii_candidate[:-1]
    parts = ascii_candidate.split(".")
    if 1 <= len(parts) <= 4 and all(
        part and (_ALL_DIGITS_RE.fullmatch(part) or _HEX_LABEL_RE.fullmatch(part))
        for part in parts
    ):
        return True
    return False


def _normalize_host(raw: str) -> str:
    """Validate and normalize a concrete DNS hostname to lowercase ASCII."""
    if not isinstance(raw, str) or not raw:
        raise EgressError("Host name cannot be empty.")
    if len(raw) > _MAX_HOST_INPUT:
        raise EgressError("Host name is too long.")
    if _has_control_or_space(raw):
        raise EgressError("Host name cannot contain spaces or control characters.")
    if "://" in raw:
        raise EgressError("Host name cannot include a URL scheme.")
    if "@" in raw:
        raise EgressError("Host name cannot include user info.")
    if "/" in raw or "\\" in raw or "?" in raw or "#" in raw:
        raise EgressError("Host name cannot include a path or query.")
    if "[" in raw or "]" in raw or ":" in raw:
        if _looks_like_ip(raw):
            raise EgressError("An IP address is not a host name.")
        raise EgressError("Host name contains invalid punctuation.")
    if "*" in raw:
        raise EgressError("Wildcards are only allowed as a leading '*.' for owner rules.")

    host = raw.lower()
    if host.endswith("."):
        host = host[:-1]
    if not host:
        raise EgressError("Host name cannot be empty.")

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise EgressError("Host name is not valid IDNA.") from exc

    if not ascii_host or len(ascii_host) > _MAX_HOST_ASCII:
        raise EgressError("Host name must be between 1 and 253 ASCII characters.")
    if _looks_like_ip(ascii_host):
        raise EgressError("An IP address is not a host name.")

    labels = ascii_host.split(".")
    if len(labels) < 2:
        raise EgressError("Host name must contain at least two labels.")

    for label in labels:
        if not (1 <= len(label) <= _MAX_LABEL_LEN):
            raise EgressError("Each host label must be between 1 and 63 characters.")
        if label[0] == "-" or label[-1] == "-":
            raise EgressError("Host labels cannot start or end with '-'.")
        if not _LABEL_CHARS_RE.fullmatch(label):
            raise EgressError("Host labels may only contain ASCII letters, digits, and '-'.")

    last = labels[-1]
    if _ALL_DIGITS_RE.fullmatch(last) or _HEX_LABEL_RE.fullmatch(last):
        raise EgressError("The last host label cannot be all digits or hexadecimal.")

    if ascii_host == "localhost" or any(
        ascii_host == suffix[1:] or ascii_host.endswith(suffix)
        for suffix in _RESERVED_SUFFIXES
    ):
        raise EgressError("Local and reserved host names are not allowed.")

    return ascii_host


def _validate_port_str(port_str: str) -> int:
    if not port_str or len(port_str) > 5 or port_str[0] == "0":
        raise EgressError("Port must be a whole number from 1 to 65535.")
    if not (port_str.isascii() and port_str.isdigit()):
        raise EgressError("Port must be a whole number from 1 to 65535.")
    port = int(port_str)
    if port < 1 or port > 65535:
        raise EgressError("Port must be a whole number from 1 to 65535.")
    return port


def rule(text: str, *, owner: bool = False) -> Rule:
    """Parse a host rule ('host', 'host:port', or owner-only '*.sub.example.com')."""
    if not isinstance(text, str) or not text:
        raise EgressError("Host rule cannot be empty.")
    if len(text) > _MAX_HOST_INPUT:
        raise EgressError("Host rule is too long.")
    if _has_control_or_space(text):
        raise EgressError("Host rule cannot contain spaces or control characters.")
    if "://" in text:
        raise EgressError("Host rule cannot include a URL scheme.")
    if "@" in text:
        raise EgressError("Host rule cannot include user info.")
    if "/" in text or "\\" in text or "?" in text or "#" in text:
        raise EgressError("Host rule cannot include a path or query.")
    if "[" in text or "]" in text:
        raise EgressError("An IP address is not a host name.")

    colon_count = text.count(":")
    if colon_count > 1:
        raise EgressError("Host rule contains too many colons.")
    if colon_count == 1:
        host_part, port_str = text.split(":", 1)
        port = _validate_port_str(port_str)
    else:
        host_part = text
        port = 443

    if not host_part:
        raise EgressError("Host name cannot be empty.")

    if "*" in host_part:
        if not owner:
            raise EgressError("Wildcard rules require owner approval.")
        if not host_part.startswith("*."):
            raise EgressError("Wildcard rules must start with '*.'.")
        base = host_part[2:]
        if "*" in base:
            raise EgressError("Only a single leading wildcard is allowed.")
        normalized_base = _normalize_host(base)
        if normalized_base in _PUBLIC_SUFFIXES:
            raise EgressError("Wildcard rules cannot cover a public suffix.")
        return Rule(host=f"*.{normalized_base}", port=port)

    return Rule(host=_normalize_host(host_part), port=port)


def _rule_covers_host(r: Rule, norm_host: str) -> bool:
    if r.host.startswith("*."):
        suffix = r.host[1:]
        if not norm_host.endswith(suffix):
            return False
        prefix = norm_host[: len(norm_host) - len(suffix)]
        return bool(prefix) and "." not in prefix
    return r.host == norm_host


@dataclass(frozen=True)
class Policy:
    """An immutable allow-list of egress rules."""

    rules: tuple[Rule, ...]

    def allows(self, host: str, port: int) -> tuple[bool, str]:
        """Return (True, '') if host:port is permitted, else (False, reason)."""
        if not isinstance(host, str):
            return False, "host name is not valid"
        if _looks_like_ip(host):
            return False, "an address is not a name"
        try:
            norm_host = _normalize_host(host)
        except EgressError as exc:
            return False, str(exc)

        valid_port = isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
        host_matched = False
        for r in self.rules:
            if _rule_covers_host(r, norm_host):
                host_matched = True
                if valid_port and r.port == port:
                    return True, ""

        if host_matched or not valid_port:
            return False, f"port {port} was not asked for"
        return False, f"{norm_host} is not on the list"


def policy(texts: Iterable[str], *, owner: bool = False, limit: int = 50) -> Policy:
    """Build a de-duplicated Policy from rule strings, enforcing at most limit rules."""
    if limit < 0:
        raise EgressError("Policy rule limit cannot be negative.")
    seen: dict[Rule, None] = {}
    for text in texts:
        parsed = rule(text, owner=owner)
        if parsed not in seen:
            seen[parsed] = None
            if len(seen) > limit:
                raise EgressError(f"Policy cannot exceed {limit} rules.")
    return Policy(rules=tuple(seen))


def _is_public_ipv4(addr: ipaddress.IPv4Address) -> bool:
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or addr in _CGNAT_NET
        or not addr.is_global
    )


def _is_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv4Address):
        return _is_public_ipv4(addr)
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or addr.is_site_local
        or not addr.is_global
    ):
        return False
    if addr.ipv4_mapped is not None:  # Python versions disagree about these, and no site needs one
        return False
    if addr.sixtofour is not None and not _is_public_ipv4(addr.sixtofour):
        return False
    if addr.teredo is not None:
        server, client = addr.teredo
        if not _is_public_ipv4(server) or not _is_public_ipv4(client):
            return False
    if addr in _NAT64_NET:
        embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if not _is_public_ipv4(embedded):
            return False
    return True


def addresses(
    host: str,
    port: int,
    *,
    resolve: Callable[..., list[tuple[int, int, int, str, tuple[object, ...]]]] = socket.getaddrinfo,
) -> list[str]:
    """Resolve host once and return up to 16 unique public IP addresses in order."""
    if not isinstance(host, str) or not host or len(host) > _MAX_HOST_INPUT or _has_control_or_space(host):
        raise EgressError("Host name is invalid for resolution.")
    if not isinstance(port, int) or isinstance(port, bool) or port < 1 or port > 65535:
        raise EgressError("Port must be a whole number from 1 to 65535.")

    try:
        infos = resolve(host, port)
    except OSError as exc:
        raise EgressError("Could not resolve host name.") from exc

    if not infos:
        raise EgressError("Host name did not resolve to any addresses.")

    ordered: list[str] = []
    seen: set[str] = set()
    for info in infos:
        try:
            sockaddr = info[4]
            raw_addr = sockaddr[0]
        except (IndexError, TypeError) as exc:
            raise EgressError("Resolver returned an invalid address entry.") from exc
        if not isinstance(raw_addr, str) or not raw_addr:
            raise EgressError("Resolver returned an invalid address.")
        stripped, *zone_id = raw_addr.split("%", 1)
        if zone_id or (len(sockaddr) >= 4 and sockaddr[3]):
            raise EgressError("Scoped addresses are not allowed.")
        try:
            ip_obj = ipaddress.ip_address(stripped)
        except ValueError as exc:
            raise EgressError("Resolver returned an unparseable address.") from exc

        canonical = str(ip_obj)
        if canonical in seen:
            continue
        if not _is_public_ip(ip_obj):
            raise EgressError("Resolved address is not a public global address.")
        seen.add(canonical)
        ordered.append(canonical)

    return ordered[:_MAX_ADDRESSES]


def _parse_sni_extension(ext_data: memoryview) -> str | None:
    ext_len = len(ext_data)
    if ext_len < 2:
        return None
    list_len = int.from_bytes(ext_data[0:2], "big")
    list_end = 2 + list_len
    if list_end > ext_len:
        return None
    spos = 2
    while spos < list_end:
        if spos + 3 > list_end:
            return None
        name_type = ext_data[spos]
        name_len = int.from_bytes(ext_data[spos + 1 : spos + 3], "big")
        spos += 3
        if spos + name_len > list_end:
            return None
        if name_type == 0:
            if name_len == 0:
                return None
            raw_name = bytes(ext_data[spos : spos + name_len])
            try:
                host_str = raw_name.decode("ascii")
            except UnicodeDecodeError:
                return None
            if _has_control_or_space(host_str):
                return None
            return host_str
        spos += name_len
    return None


def server_name(first: bytes) -> str | None:
    """Extract the TLS SNI hostname from the start of a ClientHello, or return None."""
    if not isinstance(first, (bytes, bytearray, memoryview)):
        return None
    buf = memoryview(first)[:_MAX_CLIENT_HELLO_BYTES]
    total = len(buf)
    if total < 5:
        return None
    if buf[0] != 22:
        return None
    record_len = int.from_bytes(buf[3:5], "big")
    record_end = 5 + record_len
    if record_len < 4 or record_end > total:
        return None

    pos = 5
    if buf[pos] != 1:
        return None
    hs_len = int.from_bytes(buf[pos + 1 : pos + 4], "big")
    pos += 4
    hs_end = pos + hs_len
    if hs_end > record_end:
        return None

    # client_version (2) + random (32)
    if pos + 34 > hs_end:
        return None
    pos += 34

    # legacy_session_id
    if pos + 1 > hs_end:
        return None
    sid_len = buf[pos]
    pos += 1
    if pos + sid_len > hs_end:
        return None
    pos += sid_len

    # cipher_suites
    if pos + 2 > hs_end:
        return None
    cs_len = int.from_bytes(buf[pos : pos + 2], "big")
    pos += 2
    if cs_len % 2 != 0 or pos + cs_len > hs_end:
        return None
    pos += cs_len

    # legacy_compression_methods
    if pos + 1 > hs_end:
        return None
    comp_len = buf[pos]
    pos += 1
    if pos + comp_len > hs_end:
        return None
    pos += comp_len

    # extensions (optional)
    if pos == hs_end:
        return None
    if pos + 2 > hs_end:
        return None
    ext_total_len = int.from_bytes(buf[pos : pos + 2], "big")
    pos += 2
    ext_end = pos + ext_total_len
    if ext_end > hs_end:
        return None

    while pos < ext_end:
        if pos + 4 > ext_end:
            return None
        ext_type = int.from_bytes(buf[pos : pos + 2], "big")
        ext_len = int.from_bytes(buf[pos + 2 : pos + 4], "big")
        pos += 4
        if pos + ext_len > ext_end:
            return None
        if ext_type == 0:
            return _parse_sni_extension(buf[pos : pos + ext_len])
        pos += ext_len

    return None


def same_site(asked: str, named: str | None) -> bool:
    """Return True only when named is a valid hostname equal to asked after normalization."""
    if named is None or not isinstance(asked, str) or not isinstance(named, str):
        return False
    try:
        return _normalize_host(asked) == _normalize_host(named)
    except EgressError:
        return False
