from __future__ import annotations

import json

import pytest

from faraday_ops import cli
from faraday_ops import config as config_mod
from faraday_ops import connect_export as ce

SERVERS = [
    ce.ShareServer("stdio", ("/abs/bin", "arg1"), None, ("DEMO_ENV",), None),
    ce.ShareServer("web", None, "http://127.0.0.1:9999/mcp", (), "TOKEN_ENV"),
]


@pytest.fixture(autouse=True)
def hermetic(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    (tmp_path / "repo").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(config_mod, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.setattr(config_mod, "load", lambda path=None: {})
    monkeypatch.setattr(ce, "shareable", lambda *a, **k: list(SERVERS))


def run(*argv):
    return cli.main(["connect", *argv])


def states(capsys):
    data = json.loads(capsys.readouterr().out)
    return data, {t["target"]: t["state"] for t in data["targets"]}


def test_no_flags_lists_servers_and_states(capsys):
    assert run("--json") == 0
    data, st = states(capsys)
    assert data["servers"] == ["stdio", "web"]
    assert st == {
        "claude": "missing",
        "copilot": "missing",
        "opencode": "missing",
        "gemini": "missing",
        "qwen": "missing",
        "antigravity": "missing",
        "hermes": "missing",
        "codex": "unverified",
    }


def test_export_reports_states_as_json(tmp_path, capsys):
    assert run("--export", "claude,opencode", "--json") == 0
    _, st = states(capsys)
    assert st == {"claude": "created", "opencode": "created"}
    claude = json.loads((tmp_path / "home" / ".claude.json").read_text())
    assert set(claude["mcpServers"]) == {"faraday-stdio", "faraday-web"}
    assert not (tmp_path / "home" / ".copilot").exists()
    assert run("--export", "claude", "--json") == 0
    assert states(capsys)[1] == {"claude": "unchanged"}


def test_check_exits_one_on_drift_and_zero_after_export(capsys, monkeypatch):
    assert run("--check") == 1
    capsys.readouterr()
    assert run("--export", "claude,copilot,opencode") == 0
    capsys.readouterr()
    assert run("--check") == 0
    assert "claude: ok" in capsys.readouterr().out
    monkeypatch.setattr(ce, "shareable", lambda *a, **k: SERVERS[:1])  # unshared: stale
    assert run("--check", "--json") == 1
    assert set(states(capsys)[1].values()) == {"stale"}


def test_dry_run_writes_nothing(tmp_path, capsys):
    assert run("--export", "claude", "--dry-run", "--json") == 0
    assert states(capsys)[1] == {"claude": "created"}
    assert not (tmp_path / "home" / ".claude.json").exists()


def test_unknown_target_exits_two(capsys):
    assert run("--export", "claude,codex") == 2
    err = capsys.readouterr().err
    assert "codex" in err and "claude" in err and "copilot" in err and "opencode" in err


def test_a_refusal_is_one_line_per_target_and_nonzero(tmp_path, capsys):
    (tmp_path / "home" / ".claude.json").write_text("{not json")
    assert run("--export", "claude") == 1
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(lines) == 1 and "claude: refused" in lines[0]
    assert "Traceback" not in captured.err + captured.out
    assert (tmp_path / "home" / ".claude.json").read_text() == "{not json"
