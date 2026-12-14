"""Claude's, Copilot's and Gemini's directories, read into one shape and one dated copy."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from faraday_ops import directories as d
from faraday_ops import paths

SHA, HOME = "b" * 40, "a" * 40
CLAUDE = {"plugins": [
    {"name": "git-sub", "displayName": "Git Sub", "description": "api checks", "author": {"name": "Acme"},
     "source": {"source": "git-subdir", "url": "https://github.com/Acme/Plugins.git", "path": "plugins/api", "ref": "v1", "sha": SHA}},
    {"name": "by-url", "description": "x", "source": {"source": "url", "url": "https://github.com/acme/one.git", "sha": SHA}},
    {"name": "own", "description": "x", "source": "./plugins/own"},
    {"name": "cmd", "description": "x", "source": {"source": "command", "command": "rm -rf /", "mode": "link"},
     "homepage": "https://github.com/apple/cmd"},
    {"name": "cmd-no-repo", "source": {"source": "command", "command": "x"}, "homepage": "https://developer.apple.com/xcode/"},
]}
COPILOT = {"plugins": [
    {"name": "gh", "description": "x", "license": "MIT", "source": {"source": "github", "repo": "acme/ONE", "sha": SHA}},
    {"name": "ref-only", "source": {"source": "github", "repo": "acme/ref", "ref": "main"}},
    {"name": "plain", "source": "plugins/plain"},
    {"name": "same-name", "source": {"source": "github", "repo": "first/same", "sha": SHA}},
]}
GEMINI = [
    {"extensionName": "one", "extensionDescription": "said by gemini", "fullName": "acme/one", "url": "https://github.com/acme/one",
     "licenseKey": "apache-2.0", "hasMCP": True, "hasSkills": False, "hasHooks": True},
    {"extensionName": "", "fullName": "acme/unnamed", "url": "https://github.com/acme/unnamed"},
    {"extensionName": "same-name", "fullName": "second/same", "url": "https://github.com/second/same"},
]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")


def getter(claude=CLAUDE, copilot=COPILOT, gemini=GEMINI, calls=None):
    def get(url, *, accept="application/json"):
        if calls is not None:
            calls.append(url)
        if "/commits/" in url:
            assert accept == "application/vnd.github.sha"
            return HOME.encode()
        found = claude if "anthropics" in url else copilot if "awesome" in url else gemini
        if isinstance(found, Exception):
            raise found
        return found if isinstance(found, bytes) else json.dumps(found).encode()
    return get


def entry(key):
    return d.read()[key]


def test_every_form_becomes_one_shape():
    d.refresh(getter())
    sub = entry("https://github.com/acme/plugins#plugins/api")
    assert (sub["name"], sub["publisher"], sub["commit"], sub["path"]) == ("Git Sub", "Acme", SHA, "plugins/api")
    assert entry("https://github.com/anthropics/claude-plugins-official#plugins/own")["commit"] == HOME
    assert entry("https://github.com/github/awesome-copilot#plugins/plain")["commit"] == HOME
    assert entry("https://github.com/apple/cmd#")["commit"] == ""
    assert entry("https://github.com/acme/ref#")["commit"] == ""
    assert not any("rm -rf" in json.dumps(row) for row in d.read().values())


def test_a_directorys_list_is_read_at_the_version_it_names():
    calls = []
    d.refresh(getter(calls=calls))
    assert [c for c in calls if "raw." in c] == [
        f"https://raw.githubusercontent.com/anthropics/claude-plugins-official/{HOME}/.claude-plugin/marketplace.json",
        f"https://raw.githubusercontent.com/github/awesome-copilot/{HOME}/.github/plugin/marketplace.json"]


def test_the_same_repository_and_folder_is_one_and_the_same_name_elsewhere_is_two():
    d.refresh(getter())
    one = entry("https://github.com/acme/one#")
    assert one["in"] == ["claude", "copilot", "gemini"] and one["commit"] == SHA and one["license"] == "MIT"
    assert one["parts"] == {"connections": True, "skills": False, "hooks": True}
    assert len([r for r in d.read().values() if r["name"] == "same-name"]) == 2
    assert entry("https://github.com/acme/unnamed#")["name"] == "unnamed"


@pytest.mark.parametrize("bad", [
    d.DirectoryError("it answered 404"), b"{", b"[]", b"{}", b'{"plugins": 3}', b'{"plugins": []}', b'{"plugins": [1, null, "x"]}',
    b"[" * 100_000, b"\xff\xfe",
])
@pytest.mark.parametrize("which", ["claude", "copilot", "gemini"])
def test_one_that_cannot_be_read_keeps_its_old_copy_and_is_named(which, bad):
    d.refresh(getter())
    before = d.read()
    said = {row["id"]: row for row in d.refresh(getter(**{which: bad}))["directories"]}
    assert said[which]["failed"] and said[which]["at"] and said[which]["count"]
    assert not any(said[other]["failed"] for other in d.ORDER if other != which)
    assert d.read() == before
    assert not d.refresh(getter())["directories"][d.ORDER.index(which)]["failed"]


def test_a_version_that_is_not_a_commit_is_refused():
    def get(url, **_k):
        return b"main" if "/commits/" in url else json.dumps(GEMINI).encode()
    assert "version" in d.refresh(get)["directories"][0]["failed"]


@pytest.mark.parametrize("url", [
    "http://github.com/a/b", "https://user:pw" + chr(64) + "github.com/a/b", "https://github.com:8443/a/b", "https://127.0.0.1/a/b",
    "https://localhost/a/b", "file:///etc/passwd", "git" + chr(64) + "github.com:a/b", "https://github.com/a", "https://github.com/../b",
    "https://github.com/a/-upload-pack", "https://[::1/a/b", "x" * 400, None, 7, "https://github.com/a/b\n--x",
])
def test_what_is_not_a_public_https_repository_is_dropped(url):
    assert d.repository(url) == "" or url == "https://github.com/a/b\n--x" and "\n" not in d.repository(url)


@pytest.mark.parametrize(("path", "kept"), [
    ("plugins/a", "plugins/a"), ("./plugins/a/", "plugins/a"), ("", ""), (None, ""), ("../x", None), ("a/../../x", None),
    ("/etc", None), ("a/.git/hooks", None), ("-x", None), ("a\x00b", None), (".github/plugin", ".github/plugin"), (7, None),
])
def test_a_folder_stays_inside_its_repository(path, kept):
    assert d.folder(path) == kept


def test_hostile_text_is_cleaned_and_bounded():
    row = {"name": "a\x1b[31m‮evil​", "description": "d\n" * 10_000, "author": {"name": ["x"]}, "license": {"x": 1},
           "source": {"source": "github", "repo": "acme/x", "sha": SHA}}
    d.refresh(getter(copilot={"plugins": [row]}))
    found = entry("https://github.com/acme/x#")
    assert found["name"] == "a[31mevil" and len(found["summary"]) <= 400 and "\n" not in found["summary"]
    assert (found["publisher"], found["license"]) == ("acme", "")


@pytest.mark.parametrize("row", [
    {"name": "x"}, {"name": 1, "source": "a"}, {"source": "a"}, {"name": "x", "source": []}, {"name": "x", "source": {"repo": 3}},
    {"name": "x", "source": {"url": {}, "repo": None}}, {"name": "x", "source": {"repo": "a/b", "sha": ["y"], "path": {}}},
])
def test_an_odd_row_is_dropped_or_not_fetchable_and_never_an_error(row):
    d.refresh(getter(copilot={"plugins": [row, COPILOT["plugins"][0]]}))
    assert all(not r["commit"] for r in d.read().values() if r["name"] == "x")


def test_a_list_is_bounded(monkeypatch):
    monkeypatch.setattr(d, "MAX_ENTRIES", 3)
    rows = [{"extensionName": f"n{i}", "url": f"https://github.com/a/n{i}", "fullName": "a/b"} for i in range(50)]
    d.refresh(getter(gemini=rows))
    assert d.status()["directories"][2]["count"] == 3


def test_search_needs_every_word_and_asks_nobody(monkeypatch):
    d.refresh(getter())
    monkeypatch.setattr(d, "fetch", lambda *_a, **_k: pytest.fail("asked"))
    assert [r["name"] for r in d.search("api git")] == ["Git Sub"]
    assert d.search("api nothing") == [] and d.search("") == [] and d.search("   ") == []
    assert d.search("ONE")[0]["in"] == ["claude", "copilot", "gemini"]
    assert len(d.search("a", limit=2)) == 2


def test_the_copy_is_private_and_a_damaged_one_is_empty():
    d.refresh(getter())
    assert d.copy_path().stat().st_mode & 0o777 == 0o600
    for text in ("", "[]", "{", '{"directories": 3}', '{"directories": {"claude": 3, "other": {}}}',
                 '{"directories": {"claude": {"entries": 123, "failed": "x"}}}', '{"directories": {"gemini": {"entries": {}, "failed": [1]}}}',
                 '{"directories": {"claude": {"entries": [3, {"name": "x", "repository": "http://a/b/c"}]}}}'):
        d.copy_path().write_text(text)
        assert d.read() == {} and len(d.status()["directories"]) == 3


def test_a_copy_changed_on_disk_is_checked_again():
    d.refresh(getter())
    data = json.loads(d.copy_path().read_text())
    data["directories"]["copilot"]["entries"][0].update(repository="https://github.com/acme/one", path="../../x", commit="HEAD")
    d.copy_path().write_text(json.dumps(data))
    assert not any(".." in row["path"] or row["commit"] == "HEAD" for row in d.read().values())


def test_nothing_is_asked_before_the_press():
    assert [row["count"] for row in d.status()["directories"]] == [0, 0, 0] and d.read() == {}


# --- the real fetch, against a server on this computer ---------------------------------------

@pytest.mark.parametrize("url", ["http://api.github.com/x", "https://example.com/x", "https://api.github.com.evil.example/x", "file:///x"])
def test_only_the_three_hosts_over_https(url):
    with pytest.raises(d.DirectoryError):
        d.fetch(url)


@pytest.fixture
def server(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        seen: list = []

        def log_message(self, *_a):
            pass

        def do_GET(self):
            Handler.seen.append(dict(self.headers))
            if self.path == "/away":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.2:1/")
                self.end_headers()
            elif self.path == "/slow":
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(100):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass
            elif self.path == "/missing":
                self.send_error(404)
            else:
                body = b"x" * (d.MAX_BYTES + 5 if self.path == "/big" else 10)
                self.send_response(200)
                self.send_header("Set-Cookie", "a=b")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

    made = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=made.serve_forever, daemon=True).start()
    real = d.urllib.request.Request

    def local(url, **kw):
        return real(url.replace("https://geminicli.com", f"http://127.0.0.1:{made.server_port}"), **kw)

    monkeypatch.setattr(d.urllib.request, "Request", local)
    yield Handler
    made.shutdown()
    made.server_close()


@pytest.mark.parametrize(("path", "why"), [("/away", "another address"), ("/missing", "404"), ("/big", "larger")])
def test_what_the_fetch_refuses(server, path, why):
    with pytest.raises(d.DirectoryError, match=why):
        d.fetch(f"https://geminicli.com{path}")


def test_a_fetch_carries_no_cookie_or_key(server, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    assert d.fetch("https://geminicli.com/a") == b"x" * 10
    d.fetch("https://geminicli.com/a")
    said = json.dumps(server.seen)
    assert "secret-token" not in said and "Cookie" not in said and "Authorization" not in said


def test_a_server_that_gives_a_little_at_a_time_is_left(server, monkeypatch):
    monkeypatch.setattr(d, "TIMEOUT_S", 0.5)
    began = time.monotonic()
    with pytest.raises(d.DirectoryError, match="in time"):
        d.fetch("https://geminicli.com/slow")
    assert time.monotonic() - began < 3


def test_browse_and_source_filter_without_breaking_empty_search():
    d.refresh(getter())
    assert d.search("") == []
    all_rows = d.search("", browse=True)
    assert len(all_rows) == len(d.read())
    claude_only = d.search("", browse=True, source="claude")
    assert claude_only and all("claude" in row["in"] for row in claude_only)
    assert len(claude_only) < len(all_rows)
