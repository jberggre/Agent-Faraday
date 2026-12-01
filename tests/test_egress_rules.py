"""Tests for faraday_ops.workbench.egress_rules."""

from __future__ import annotations

import ipaddress
import random
import socket
import struct
import time

import pytest

from faraday_ops.workbench.egress_rules import (
    EgressError,
    Policy,
    Rule,
    addresses,
    policy,
    rule,
    same_site,
    server_name,
)

_PUBLIC_SUFFIXES = (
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
)


def _fake_resolve_factory(addrs: list[str] | None = None, *, scope_id: int = 0, error: OSError | None = None):
    calls: list[tuple[str, int]] = []

    def _resolve(host: str, port: int) -> list[tuple[int, int, int, str, tuple[object, ...]]]:
        calls.append((host, port))
        if error is not None:
            raise error
        result: list[tuple[int, int, int, str, tuple[object, ...]]] = []
        for addr in addrs or []:
            if ":" in addr:
                result.append((socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addr, port, 0, scope_id)))
            else:
                result.append((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addr, port)))
        return result

    return _resolve, calls


def _build_client_hello(
    sni: str | None,
    *,
    include_grease: bool = True,
    include_extensions: bool = True,
    record_type: int = 22,
    handshake_type: int = 1,
    sni_name_type: int = 0,
) -> bytes:
    extensions = b""
    if include_grease:
        extensions += struct.pack("!HHB", 0x0A0A, 1, 0x00)
    if sni is not None:
        raw_name = sni.encode("ascii")
        entry = struct.pack("!BH", sni_name_type, len(raw_name)) + raw_name
        sni_list = struct.pack("!H", len(entry)) + entry
        extensions += struct.pack("!HH", 0x0000, len(sni_list)) + sni_list

    ext_block = struct.pack("!H", len(extensions)) + extensions if include_extensions else b""
    client_version = struct.pack("!H", 0x0303)
    random_bytes = bytes(range(32))
    session_id = struct.pack("!B", 32) + bytes(32)
    cipher_suites = struct.pack("!HHH", 4, 0x1301, 0xC02F)
    compression = struct.pack("!BB", 1, 0)
    body = client_version + random_bytes + session_id + cipher_suites + compression + ext_block

    hs_header = struct.pack("!B", handshake_type) + struct.pack("!I", len(body))[1:]
    handshake = hs_header + body
    return struct.pack("!BHH", record_type, 0x0301, len(handshake)) + handshake


def test_egress_error_is_value_error() -> None:
    err = EgressError("Host name is not allowed.")
    assert isinstance(err, ValueError)
    assert str(err) == "Host name is not allowed."


def test_rule_dataclass_defaults_and_frozen() -> None:
    r = Rule(host="example.com")
    assert r == Rule(host="example.com", port=443)
    with pytest.raises(AttributeError):
        r.port = 80  # type: ignore[misc]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("example.com", Rule("example.com", 443)),
        ("EXAMPLE.COM", Rule("example.com", 443)),
        ("Example.COM.", Rule("example.com", 443)),
        ("sub.example.com", Rule("sub.example.com", 443)),
        ("a-b.example.com", Rule("a-b.example.com", 443)),
        ("127.0.0.1.example.com", Rule("127.0.0.1.example.com", 443)),
        ("0x1.example.com", Rule("0x1.example.com", 443)),
        ("münchen.de", Rule("xn--mnchen-3ya.de", 443)),
        ("MÜNCHEN.DE.", Rule("xn--mnchen-3ya.de", 443)),
        ("xn--mnchen-3ya.de", Rule("xn--mnchen-3ya.de", 443)),
        ("example.com:443", Rule("example.com", 443)),
        ("example.com:80", Rule("example.com", 80)),
        ("example.com:8443", Rule("example.com", 8443)),
        ("example.com:1", Rule("example.com", 1)),
        ("example.com:65535", Rule("example.com", 65535)),
        ("a" * 63 + ".com", Rule("a" * 63 + ".com", 443)),
        (("a." * 125) + "com", Rule(("a." * 125) + "com", 443)),
    ],
)
def test_rule_valid_exact(text: str, expected: Rule) -> None:
    assert rule(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("*.sub.example.com", Rule("*.sub.example.com", 443)),
        ("*.API.GitHub.COM.", Rule("*.api.github.com", 443)),
        ("*.sub.example.com:8443", Rule("*.sub.example.com", 8443)),
        ("*.sub.example.com:80", Rule("*.sub.example.com", 80)),
        ("*.myorg.github.io", Rule("*.myorg.github.io", 443)),
        ("*.s3.amazonaws.com", Rule("*.s3.amazonaws.com", 443)),
        ("*.githubusercontent.com", Rule("*.githubusercontent.com", 443)),
        ("*.münchen.de", Rule("*.xn--mnchen-3ya.de", 443)),
    ],
)
def test_rule_valid_owner_wildcards(text: str, expected: Rule) -> None:
    with pytest.raises(EgressError):
        rule(text, owner=False)
    assert rule(text, owner=True) == expected


@pytest.mark.parametrize("suffix", _PUBLIC_SUFFIXES)
def test_rule_rejects_public_suffix_wildcards(suffix: str) -> None:
    with pytest.raises(EgressError):
        rule(f"*.{suffix}", owner=True)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        ".",
        "..",
        ":443",
        "example",
        "localhost",
        "foo.localhost",
        "printer.local",
        "db.internal",
        "nas.lan",
        "router.home",
        "git.corp",
        "wiki.intranet",
        "api.private",
        "site.test",
        "bad.invalid",
        "docs.example",
        "hidden.onion",
        "box.home.arpa",
        "home.arpa",
        "https://example.com",
        "http://example.com",
        "ftp://example.com:21",
        "http:example.com",
        "example.com/path",
        "example.com/",
        "example.com\\path",
        "example.com?q=1",
        "example.com#frag",
        "user@example.com",
        "user:pass@example.com",
        " example.com",
        "example.com ",
        "ex ample.com",
        "example.com: 443",
        "\texample.com",
        "example.com\n",
        "example\x00.com",
        "example\x1f.com",
        "example\x7f.com",
        "example\u0085.com",
        ".example.com",
        "example.com..",
        "ex..ample.com",
        "-example.com",
        "example-.com",
        "ex_ample.com",
        "a" * 64 + ".com",
        ("a." * 126) + "com",
        "example.123",
        "example.0x1f",
        "example.0x0",
        "127.0.0.1",
        "127.0.0.1:443",
        "127.1",
        "10.1",
        "127.0.1",
        "2130706433",
        "0",
        "0x7f000001",
        "0x7f.0.0.1",
        "0x7f.0x1",
        "127.0x1",
        "0177.0.0.1",
        "017700000001",
        "0177.1",
        "[::1]",
        "[::1]:443",
        "[2001:db8::1]",
        "::1",
        "example.com:0",
        "example.com:65536",
        "example.com:-1",
        "example.com:+443",
        "example.com:080",
        "example.com:abc",
        "example.com:",
        "example.com:443:443",
        "*",
        "*.*",
        "*.*.example.com",
        "sub.*.example.com",
        "*foo.example.com",
        "foo*.example.com",
        "*.localhost",
        "*.foo.local",
        "*.home.arpa",
        "\ud800.com",
    ],
)
def test_rule_refuses_invalid_inputs(bad: str) -> None:
    with pytest.raises(EgressError):
        rule(bad, owner=True)


@pytest.mark.parametrize(
    ("rules_in", "host", "port", "expected_ok", "expected_reason"),
    [
        (["example.com"], "example.com", 443, True, ""),
        (["example.com"], "EXAMPLE.COM.", 443, True, ""),
        (["münchen.de"], "xn--mnchen-3ya.de", 443, True, ""),
        (["example.com"], "example.com", 80, False, "port 80 was not asked for"),
        (["example.com"], "example.com", 22, False, "port 22 was not asked for"),
        (["example.com:80"], "example.com", 80, True, ""),
        (["example.com"], "other.com", 443, False, "other.com is not on the list"),
        (["example.com"], "sub.example.com", 443, False, "sub.example.com is not on the list"),
        (["*.sub.example.com"], "api.sub.example.com", 443, True, ""),
        (["*.sub.example.com"], "API.SUB.EXAMPLE.COM.", 443, True, ""),
        (["*.sub.example.com"], "sub.example.com", 443, False, "sub.example.com is not on the list"),
        (["*.sub.example.com"], "a.b.sub.example.com", 443, False, "a.b.sub.example.com is not on the list"),
        (["*.sub.example.com"], "api.sub.example.com", 22, False, "port 22 was not asked for"),
        (["example.com"], "127.0.0.1", 443, False, "an address is not a name"),
        (["example.com"], "127.1", 443, False, "an address is not a name"),
        (["example.com"], "2130706433", 443, False, "an address is not a name"),
        (["example.com"], "0x7f000001", 443, False, "an address is not a name"),
        (["example.com"], "0177.0.0.1", 443, False, "an address is not a name"),
        (["example.com"], "[::1]", 443, False, "an address is not a name"),
        (["example.com"], "::1", 443, False, "an address is not a name"),
    ],
)
def test_policy_allows(
    rules_in: list[str],
    host: str,
    port: int,
    expected_ok: bool,
    expected_reason: str,
) -> None:
    p = policy(rules_in, owner=True)
    ok, reason = p.allows(host, port)
    assert ok is expected_ok
    assert reason == expected_reason


@pytest.mark.parametrize(
    "weird_host",
    [
        "",
        " ",
        "\x00\x01\x7f",
        "https://example.com/a?b=c#d",
        "localhost",
        "bad.local",
        "*.sub.example.com",
        "a" * 500,
        "127.0.0.1",
        "[::1]",
        "\ud800",
        "a..b.com",
    ],
)
def test_policy_allows_never_raises_on_any_str(weird_host: str) -> None:
    p = policy(["example.com"])
    ok, reason = p.allows(weird_host, 443)
    assert ok is False
    assert isinstance(reason, str)
    assert reason


def test_policy_deduplicates_and_enforces_limit() -> None:
    p = policy(["Example.COM.", "example.com", "pypi.org", "EXAMPLE.COM:443", "pypi.org"])
    assert isinstance(p, Policy)
    assert p.rules == (Rule("example.com", 443), Rule("pypi.org", 443))

    names_with_dups = [f"h{i}.example.com" for i in range(50)] + ["H0.EXAMPLE.COM."]
    p50 = policy(names_with_dups)
    assert len(p50.rules) == 50

    with pytest.raises(EgressError):
        policy(f"h{i}.example.com" for i in range(51))

    with pytest.raises(EgressError):
        policy(["*.sub.example.com"], owner=False)
    assert policy(["*.sub.example.com"], owner=True).rules == (Rule("*.sub.example.com", 443),)


def test_addresses_public_order_dedup_cap_and_single_call() -> None:
    addrs = [f"93.184.216.{i}" for i in range(1, 22)]
    # Repeat first address and mix IPv6 to verify deduplication, ordering, and 16-entry cap.
    raw = [addrs[0], "2606:2800:220:1:248:1893:25c8:1946", addrs[0]] + addrs[1:]
    fake, calls = _fake_resolve_factory(raw)

    result = addresses("example.com", 443, resolve=fake)
    assert calls == [("example.com", 443)]
    assert len(result) == 16
    assert result[0] == "93.184.216.1"
    assert result[1] == "2606:2800:220:1:248:1893:25c8:1946"
    assert len(set(result)) == 16


def test_addresses_empty_or_gaierror_raises() -> None:
    empty_resolve, calls = _fake_resolve_factory([])
    with pytest.raises(EgressError):
        addresses("example.com", 443, resolve=empty_resolve)
    assert len(calls) == 1

    err_resolve, calls2 = _fake_resolve_factory(error=socket.gaierror("fail"))
    with pytest.raises(EgressError):
        addresses("example.com", 443, resolve=err_resolve)
    assert len(calls2) == 1


@pytest.mark.parametrize(
    ("bad_addr", "scope_id"),
    [
        ("10.0.0.1", 0),
        ("172.16.0.1", 0),
        ("192.168.1.1", 0),
        ("127.0.0.1", 0),
        ("169.254.169.254", 0),
        ("224.0.0.1", 0),
        ("240.0.0.1", 0),
        ("0.0.0.0", 0),
        ("100.64.0.1", 0),
        ("100.127.255.254", 0),
        ("192.0.2.1", 0),
        ("198.18.0.1", 0),
        ("::1", 0),
        ("fe80::1", 0),
        ("fc00::1", 0),
        ("fd00::1", 0),
        ("ff02::1", 0),
        ("::", 0),
        ("2001:db8::1", 0),
        ("::ffff:127.0.0.1", 0),
        ("::ffff:10.0.0.1", 0),
        ("::ffff:100.64.0.1", 0),
        ("::ffff:93.184.216.34", 0),
        ("2002:7f00:0001::1", 0),
        ("2002:0a00:0001::1", 0),
        ("2001:0000:0808:0808:0000:ffff:80ff:fffe", 0),
        ("2001:0000:0a00:0001:0000:ffff:f7f7:f7f7", 0),
        ("64:ff9b::7f00:1", 0),
        ("64:ff9b::0a00:1", 0),
        ("64:ff9b::6440:1", 0),
        ("64:ff9b::a9fe:a9fe", 0),
        ("fe80::1%eth0", 0),
        ("2606:2800:220:1:248:1893:25c8:1946%eth0", 0),
        ("2606:2800:220:1:248:1893:25c8:1946", 2),
    ],
)
def test_addresses_refuses_non_public_or_scoped(bad_addr: str, scope_id: int) -> None:
    # Put bad address after 18 public ones to ensure every answer is checked before capping at 16.
    mixed = [f"93.184.216.{i}" for i in range(1, 19)] + [bad_addr]
    fake, _ = _fake_resolve_factory(mixed, scope_id=scope_id)
    with pytest.raises(EgressError):
        addresses("example.com", 443, resolve=fake)


def test_server_name_valid_grease_and_every_truncation() -> None:
    hello = _build_client_hello("api.github.com", include_grease=True)
    assert server_name(hello) == "api.github.com"
    assert server_name(hello + b"trailing-bytes") == "api.github.com"

    for cut in range(len(hello)):
        assert server_name(hello[:cut]) is None


@pytest.mark.parametrize(
    "packet",
    [
        b"",
        b"\x17\x03\x01\x00\x05hello",
        _build_client_hello("api.github.com", record_type=23),
        _build_client_hello("api.github.com", handshake_type=2),
        _build_client_hello(None, include_extensions=False),
        _build_client_hello(None, include_extensions=True),
        _build_client_hello("api.github.com", sni_name_type=1),
        _build_client_hello(""),
        b"\x16\x03\x01\xff\xff" + b"\x01\x00\x00\x10" + b"\x00" * 30,
        b"\x16\x03\x01\x00\x20\x01\xff\xff\xff" + b"\x00" * 30,
    ],
)
def test_server_name_non_client_hello_or_missing_sni(packet: bytes) -> None:
    assert server_name(packet) is None


def test_server_name_300_random_byte_strings() -> None:
    rng = random.Random(20261201)
    for _ in range(300):
        length = rng.randint(0, 512)
        blob = rng.randbytes(length)
        if rng.random() < 0.25 and length >= 6:
            blob = b"\x16\x03\x01" + blob[3:5] + b"\x01" + blob[6:]
        result = server_name(blob)
        assert result is None or isinstance(result, str)


def test_server_name_bounded_at_16384_bytes() -> None:
    hello = _build_client_hello("pypi.org", include_grease=True)
    assert server_name(hello + b"\x00" * 100_000) == "pypi.org"

    # A record whose declared length exceeds 16384 cannot be complete within the bound.
    oversized_header = struct.pack("!BHHB", 22, 0x0301, 16385, 1) + struct.pack("!I", 16381)[1:]
    assert server_name(oversized_header + b"\x00" * 20_000) is None


@pytest.mark.parametrize(
    ("asked", "named", "expected"),
    [
        ("example.com", "example.com", True),
        ("Example.COM.", "example.com", True),
        ("münchen.de", "xn--mnchen-3ya.de", True),
        ("example.com", None, False),
        ("example.com", "evil.com", False),
        ("example.com", "sub.example.com", False),
        ("example.com", "127.0.0.1", False),
        ("127.0.0.1", "127.0.0.1", False),
        ("localhost", "localhost", False),
        ("foo.local", "foo.local", False),
        ("example.com", "", False),
    ],
)
def test_same_site(asked: str, named: str | None, expected: bool) -> None:
    assert same_site(asked, named) is expected


def test_hostile_inputs_finish_under_half_second() -> None:
    long_label = ("a" * 100_000) + ".com"
    many_dots = ("a." * 50_000) + "com"
    big_bytes = b"\x16\x03\x01\x40\x00\x01\x00\x3f\xfc" + b"\x00" * 100_000

    p = policy(["example.com", "*.sub.example.com"], owner=True)
    fake_pub, _ = _fake_resolve_factory(["93.184.216.34"] * 1000)

    checks = [
        lambda: _expect_error(lambda: rule(long_label)),
        lambda: _expect_error(lambda: rule(many_dots)),
        lambda: _expect_error(lambda: policy([long_label])),
        lambda: p.allows(long_label, 443),
        lambda: p.allows(many_dots, 443),
        lambda: _expect_error(lambda: addresses(long_label, 443, resolve=fake_pub)),
        lambda: addresses("example.com", 443, resolve=fake_pub),
        lambda: server_name(big_bytes),
        lambda: same_site(long_label, many_dots),
    ]
    for fn in checks:
        start = time.monotonic()
        fn()
        elapsed = time.monotonic() - start
        assert elapsed < 0.5


def _expect_error(fn) -> None:
    with pytest.raises(EgressError):
        fn()


@pytest.mark.parametrize("address", ["fec0::1", "feff::1"])
def test_old_site_local_addresses_are_refused(address: str) -> None:
    with pytest.raises(EgressError):
        addresses("x.org", 443, resolve=lambda *_a, **_k: [(socket.AF_INET6, 1, 6, "", (address, 443, 0, 0))])


def test_an_ipv4_address_inside_ipv6_is_refused_whatever_the_python_version(monkeypatch: pytest.MonkeyPatch) -> None:
    # 3.12.3 calls these reserved; later versions ask the IPv4 address inside, which may be public.
    monkeypatch.setattr(ipaddress.IPv6Address, "is_reserved", property(lambda _self: False))
    for text in ("::ffff:93.184.216.34", "::ffff:127.0.0.1"):
        with pytest.raises(EgressError):
            addresses("a.com", 443, resolve=lambda *_a: [(10, 1, 6, "", (text, 443, 0, 0))])
