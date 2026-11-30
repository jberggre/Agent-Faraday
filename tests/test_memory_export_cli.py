from __future__ import annotations

import json

import pytest

from faraday_ops import cli
from faraday_ops import config as config_mod
from faraday_ops import memoryfiles


@pytest.fixture(autouse=True)
def hermetic(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "home").mkdir()
    fhome = tmp_path / "fhome"
    fhome.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_HOME", str(fhome))
    monkeypatch.setattr(config_mod, "REPO_ROOT", repo)
    monkeypatch.setattr(config_mod, "load", lambda path=None: {})
    memoryfiles.write("USER.md", "Prefers short answers.", home=fhome)
    memoryfiles.write("MEMORY.md", "Box runs Linux.", home=fhome)
    return repo


def run(*argv):
    return cli.main(["memory", *argv])


def test_export_writes_the_block_and_reports_states_as_json(tmp_path, capsys):
    assert run("--export", "agents,claude", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert {t["target"]: t["state"] for t in data["targets"]} == {
        "agents": "created",
        "claude": "created",
    }
    assert "Prefers short answers." in (tmp_path / "repo" / "AGENTS.md").read_text()
    assert run("--export", "agents", "--export", "claude", "--json") == 0
    states = {t["state"] for t in json.loads(capsys.readouterr().out)["targets"]}
    assert states == {"unchanged"}


def test_check_exits_one_when_a_target_is_stale(tmp_path, capsys):
    assert run("--export", "agents") == 0
    memoryfiles.write("USER.md", "Changed.", home=tmp_path / "fhome")
    capsys.readouterr()
    assert run("--export", "agents", "--check") == 1
    assert "agents: stale" in capsys.readouterr().out
    assert run("--export", "claude", "--check") == 1
    assert "claude: missing" in capsys.readouterr().out
    assert not (tmp_path / "repo" / "CLAUDE.md").exists()


def test_check_exits_zero_after_export(tmp_path, capsys):
    (tmp_path / "home" / ".claude").mkdir(parents=True, exist_ok=True)
    assert run("--export", "agents,claude-home") == 0
    assert run("--export", "agents,claude-home", "--check") == 0
    assert "agents: ok" in capsys.readouterr().out


def test_check_uses_configured_targets(monkeypatch, capsys):
    monkeypatch.setattr(
        config_mod, "load", lambda path=None: {"memory": {"export_targets": ["agents"]}}
    )
    assert run("--check") == 1
    assert "agents: missing" in capsys.readouterr().out
    assert run("--export", "agents") == 0
    assert run("--check") == 0


def test_dry_run_prints_the_block_and_writes_nothing(tmp_path, capsys):
    assert run("--export", "agents", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "<!-- faraday-memory:start -->" in out and "Prefers short answers." in out
    assert "agents: created" in out
    assert not (tmp_path / "repo" / "AGENTS.md").exists()


def test_unknown_target_name_exits_two_and_lists_the_known_names(capsys):
    assert run("--export", "agents,nope") == 2
    err = capsys.readouterr().err
    assert "nope" in err
    for name in ("agents", "claude", "claude-home", "codex-home"):
        assert name in err


def test_a_refusal_is_one_line_and_a_nonzero_code(tmp_path, capsys):
    # codex-home's parent (~/.codex) does not exist: refused, not a traceback.
    assert run("--export", "codex-home") == 1
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(lines) == 1 and "codex-home: refused" in lines[0]
    assert "Traceback" not in captured.err + captured.out


def test_check_with_no_targets_exits_two(capsys):
    assert run("--check") == 2
    assert "export_targets" in capsys.readouterr().err


def test_default_stats_behaviour_is_untouched(monkeypatch, capsys):
    called = []

    class Fake:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stats(self):
            called.append(True)
            return {"vector_enabled": True}

    monkeypatch.setattr(cli.knowledge_mod, "Knowledge", lambda db: Fake())
    assert run() == 0
    assert called and "vector_enabled" in capsys.readouterr().out
