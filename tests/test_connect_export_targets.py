from __future__ import annotations

import json
import os
import stat

import pytest
import yaml

from faraday_ops import connect_export as ce

STDIO = ce.ShareServer("stdio", ("/abs/bin", "arg1"), None, ("DEMO_ENV",), None)
HTTP = ce.ShareServer("web", None, "http://127.0.0.1:9999/mcp", (), "TOKEN_ENV")
BOTH = [STDIO, HTTP]
NAMES = sorted(ce.TARGETS)


def dump(target, data):
    return yaml.safe_dump(data) if target.yaml else json.dumps(data)


@pytest.fixture(autouse=True)
def hermetic(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


def target_path(tmp_path, name):
    return ce.TARGETS[name].path(tmp_path / "home", tmp_path / "repo")


def section(name, path):
    return yaml.safe_load(path.read_text())[ce.TARGETS[name].key]


def test_exact_paths(tmp_path):
    h = tmp_path / "home"
    assert target_path(tmp_path, "claude") == h / ".claude.json"
    assert target_path(tmp_path, "copilot") == h / ".copilot" / "mcp-config.json"
    assert target_path(tmp_path, "opencode") == h / ".config/opencode/opencode.json"


def test_exact_entry_shapes(tmp_path):
    for name in ("claude", "copilot", "opencode"):
        path = target_path(tmp_path, name)
        ce.apply(ce.TARGETS[name], path, BOTH)
    claude = section("claude", target_path(tmp_path, "claude"))
    assert claude["faraday-stdio"] == {
        "command": "/abs/bin",
        "args": ["arg1"],
        "env": {"DEMO_ENV": "${DEMO_ENV}"},
    }
    assert claude["faraday-web"] == {
        "type": "http",
        "url": "http://127.0.0.1:9999/mcp",
        "headers": {"Authorization": "Bearer ${TOKEN_ENV}"},
    }
    cop = section("copilot", target_path(tmp_path, "copilot"))
    assert cop["faraday-stdio"] == {
        "type": "local",
        "command": "/abs/bin",
        "args": ["arg1"],
        "env": {"DEMO_ENV": "${DEMO_ENV}"},
        "tools": ["*"],
    }
    assert cop["faraday-web"]["tools"] == ["*"] and cop["faraday-web"]["type"] == "http"
    oc = section("opencode", target_path(tmp_path, "opencode"))
    assert oc["faraday-stdio"] == {
        "type": "local",
        "command": ["/abs/bin", "arg1"],
        "environment": {"DEMO_ENV": "{env:DEMO_ENV}"},
    }
    assert oc["faraday-web"] == {
        "type": "remote",
        "url": "http://127.0.0.1:9999/mcp",
        "headers": {"Authorization": "Bearer {env:TOKEN_ENV}"},
    }


@pytest.mark.parametrize("name", NAMES)
def test_adds_stdio_and_http_entries_new_file_is_0600(tmp_path, name):
    path = target_path(tmp_path, name)
    result = ce.apply(ce.TARGETS[name], path, BOTH)
    assert result["state"] == "created"
    assert result["added"] == ["stdio", "web"] and result["skipped"] == []
    assert set(section(name, path)) == {"faraday-stdio", "faraday-web"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert ce.check(ce.TARGETS[name], path, BOTH) == "ok"


@pytest.mark.parametrize("name", NAMES)
def test_keeps_hand_written_entries(tmp_path, name):
    target = ce.TARGETS[name]
    path = target_path(tmp_path, name)
    path.parent.mkdir(parents=True)
    mine = {"command": "/mine", "note": "keep"}
    path.write_text(
        dump(target, {"theme": "dark", target.key: {"mine": mine, "faraday": mine}})
    )
    ce.apply(target, path, BOTH)
    data = yaml.safe_load(path.read_text())
    assert data["theme"] == "dark"
    assert data[target.key]["mine"] == mine
    assert data[target.key]["faraday"] == mine  # no trailing dash: not ours


@pytest.mark.parametrize("name", NAMES)
def test_second_run_is_unchanged_and_byte_identical(tmp_path, name):
    path = target_path(tmp_path, name)
    ce.apply(ce.TARGETS[name], path, BOTH)
    first = path.read_bytes()
    again = ce.apply(ce.TARGETS[name], path, BOTH)
    assert again["state"] == "unchanged" and again["added"] == []
    assert path.read_bytes() == first


@pytest.mark.parametrize("name", NAMES)
def test_removes_only_entries_it_wrote(tmp_path, name):
    target = ce.TARGETS[name]
    path = target_path(tmp_path, name)
    path.parent.mkdir(parents=True)
    path.write_text(dump(target, {target.key: {"handmade": {"command": "/x"}}}))
    ce.apply(target, path, BOTH)
    result = ce.apply(target, path, [STDIO])
    assert result["removed"] == ["web"] and result["state"] == "updated"
    assert set(section(name, path)) == {"handmade", "faraday-stdio"}
    ce.apply(target, path, [])
    assert set(section(name, path)) == {"handmade"}


@pytest.mark.parametrize("name", NAMES)
def test_refuses_invalid_existing_file_and_leaves_it_untouched(tmp_path, name):
    path = target_path(tmp_path, name)
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"mcpServers": {oops')
    before = path.read_bytes()
    with pytest.raises(ce.ExportError):
        ce.apply(ce.TARGETS[name], path, BOTH)
    with pytest.raises(ce.ExportError):
        ce.check(ce.TARGETS[name], path, BOTH)
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp left


@pytest.mark.parametrize("name", NAMES)
def test_refuses_a_non_object_section(tmp_path, name):
    target = ce.TARGETS[name]
    path = target_path(tmp_path, name)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({target.key: ["x"]}))
    before = path.read_bytes()
    with pytest.raises(ce.ExportError):
        ce.apply(target, path, BOTH)
    assert path.read_bytes() == before


@pytest.mark.parametrize("name", NAMES)
def test_refuses_a_symlinked_target(tmp_path, name):
    path = target_path(tmp_path, name)
    path.parent.mkdir(parents=True)
    real = tmp_path / "real.json"
    real.write_text("{}")
    path.symlink_to(real)
    with pytest.raises(ce.ExportError):
        ce.apply(ce.TARGETS[name], path, BOTH)
    assert real.read_text() == "{}" and path.is_symlink()


@pytest.mark.parametrize("name", NAMES)
def test_refuses_a_non_regular_file(tmp_path, name):
    path = target_path(tmp_path, name)
    path.mkdir(parents=True)  # a directory where the file should be
    with pytest.raises(ce.ExportError):
        ce.apply(ce.TARGETS[name], path, BOTH)


@pytest.mark.parametrize("name", NAMES)
def test_existing_file_keeps_its_mode(tmp_path, name):
    path = target_path(tmp_path, name)
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    os.chmod(path, 0o640)
    ce.apply(ce.TARGETS[name], path, BOTH)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


@pytest.mark.parametrize("name", NAMES)
def test_skips_a_server_it_cannot_express_without_a_literal_secret(tmp_path, name):
    bad = ce.ShareServer("odd", ("/bin/x",), None, ("has space=value",), None)
    path = target_path(tmp_path, name)
    result = ce.apply(ce.TARGETS[name], path, [bad, STDIO])
    assert [s["id"] for s in result["skipped"]] == ["odd"]
    assert set(section(name, path)) == {"faraday-stdio"}
    assert "value" not in path.read_text()


@pytest.mark.parametrize("name", NAMES)
def test_no_secret_values_ever_reach_the_file(tmp_path, monkeypatch, name):
    monkeypatch.setenv("DEMO_ENV", "sekrit-1")
    monkeypatch.setenv("TOKEN_ENV", "sekrit-2")
    path = target_path(tmp_path, name)
    ce.apply(ce.TARGETS[name], path, BOTH)
    assert "sekrit" not in path.read_text()


@pytest.mark.parametrize("name", NAMES)
def test_check_reports_ok_stale_and_missing_and_creates_nothing(tmp_path, name):
    target = ce.TARGETS[name]
    path = target_path(tmp_path, name)
    assert ce.check(target, path, BOTH) == "missing"
    assert not path.exists() and not path.parent.exists()
    assert ce.check(target, path, []) == "ok"
    ce.apply(target, path, BOTH)
    assert ce.check(target, path, BOTH) == "ok"
    assert ce.check(target, path, [STDIO]) == "stale"  # extra managed entry
    changed = ce.ShareServer("stdio", ("/other",), None, (), None)
    assert ce.check(target, path, [changed, HTTP]) == "stale"
    assert ce.check(target, path, [*BOTH, ce.ShareServer("n", ("/n",), None, (), None)]) == "missing"


def test_no_servers_creates_no_file(tmp_path):
    path = target_path(tmp_path, "claude")
    assert ce.apply(ce.TARGETS["claude"], path, [])["state"] == "unchanged"
    assert not path.exists()


def test_opencode_honours_xdg_config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert (
        ce.TARGETS["opencode"].path(tmp_path / "home", tmp_path)
        == tmp_path / "xdg" / "opencode" / "opencode.json"
    )
