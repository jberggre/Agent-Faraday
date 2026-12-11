"""The roster grid: an honest cell for every job and helper, and nothing started to fill it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from faraday_ops import offload, roster, router
from faraday_ops.workbench import tools_delegate


def _cfg() -> dict[str, Any]:
    def provider(name: str, **extra: Any) -> dict[str, Any]:
        return {
            "name": name,
            "mode": "batch",
            "command": [f"stub-{name}", "{prompt}"],
            "read_only": True,
            "family": name,
            "capabilities": ["code", "text"],
            **extra,
        }

    providers = [
        provider("reader"),
        provider("writer", read_only=False),
        provider("typed", mode="tty"),
        provider("banned", blocked_reason="terms forbid it"),
    ]
    return {"offload": {"enabled": True, "chain": [p["name"] for p in providers], "providers": providers}}


@pytest.fixture
def routing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "routing.json"
    monkeypatch.setattr(router.paths, "routing_file", lambda: target)
    return target


def _provider(cfg: dict[str, Any], name: str) -> offload.Provider:
    return offload.providers(cfg)[name]


def test_the_writing_jobs_match_delegation() -> None:
    assert {role.name for role in roster.ROLES if role.writes} == set(tools_delegate.WRITING_TASKS)
    assert {role.name for role in roster.ROLES} == set(offload.KNOWN_TASKS)


def test_can_fill_says_why_not() -> None:
    cfg = _cfg()
    assert roster.can_fill(_provider(cfg, "reader"), "implement") == (False, "can't edit files")
    assert roster.can_fill(_provider(cfg, "reader"), "review") == (True, "")
    assert roster.can_fill(_provider(cfg, "writer"), "implement") == (True, "")
    assert roster.can_fill(_provider(cfg, "writer"), "review") == (
        False,
        "can't review yet: it can edit files",
    )
    assert roster.can_fill(_provider(cfg, "typed"), "research") == (False, "only works when you type in it")
    assert roster.can_fill(_provider(cfg, "banned"), "research")[1] == "blocked: terms forbid it"


def test_the_shipped_claude_helper_cannot_review_today() -> None:
    from faraday_ops import config as config_mod

    claude = offload.providers(config_mod.load())["claude"]
    assert roster.can_fill(claude, "review") == (False, "can't review yet: it can edit files")


def test_grid_cells_and_last_worked(routing_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg()
    monkeypatch.setattr(
        offload, "load_state", lambda *_a, **_k: {"providers": {"reader": {"last_ok": "2026-12-09T10:00:00+00:00"}}}
    )
    roster.set_role(cfg, "review", ["reader", "writer"])
    data = roster.grid(cfg)
    review = next(row for row in data["roles"] if row["role"] == "review")
    assert review["custom"] is True
    assert review["cells"]["reader"] == {"state": "on", "place": 1, "reason": ""}
    assert review["cells"]["writer"]["reason"] == "on, but can't: can't review yet: it can edit files"
    assert review["cells"]["typed"]["state"] == "cant"
    implement = next(row for row in data["roles"] if row["role"] == "implement")
    assert implement["custom"] is False
    assert implement["order"] == ["writer"]
    assert implement["cells"]["reader"] == {"state": "cant", "place": None, "reason": "can't edit files"}
    helpers = {row["name"]: row for row in data["helpers"]}
    assert helpers["reader"]["last_ok_words"] == "2026-12-09"
    assert helpers["writer"]["last_ok_words"] == "never run here"


def test_grid_starts_no_helper(tmp_path: Path, routing_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ran = tmp_path / "ran"
    for name in ("reader", "writer", "typed", "banned"):
        stub = bin_dir / f"stub-{name}"
        stub.write_text(f"#!/bin/sh\necho {name} >> {ran}\n")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    roster.grid(_cfg())
    roster.describe(_cfg())
    assert not ran.exists()


def test_set_role_keeps_a_helper_that_cannot_do_the_job_with_a_warning(routing_file: Path) -> None:
    result = roster.set_role(_cfg(), "implement", ["reader", "writer", "reader"])
    assert result["helpers"] == ["reader", "writer"]
    assert result["warnings"] == ["reader is on for Builds features, but can't do it: can't edit files"]
    assert json.loads(routing_file.read_text())["roles"] == {"implement": ["reader", "writer"]}


def test_set_role_refuses_unknown_names_and_jobs(routing_file: Path) -> None:
    with pytest.raises(router.RoutingError, match="no helper named ghost"):
        roster.set_role(_cfg(), "review", ["ghost"])
    with pytest.raises(router.RoutingError, match="unknown job"):
        roster.set_role(_cfg(), "juggling", ["reader"])
    assert not routing_file.exists()


def test_an_empty_list_is_saved_and_warned(routing_file: Path) -> None:
    result = roster.set_role(_cfg(), "review", [])
    assert result["warnings"] == ["nobody is on for Reviews code: Faraday will refuse to hand this job out"]
    assert json.loads(routing_file.read_text())["roles"] == {"review": []}


def test_reset_role_returns_the_job_to_the_default(routing_file: Path) -> None:
    roster.set_role(_cfg(), "review", ["reader"])
    assert roster.reset_role(_cfg(), "review")["reset"] is True
    assert json.loads(routing_file.read_text())["roles"] == {}
    assert roster.reset_role(_cfg(), "review")["reset"] is False


def test_unknown_names_in_the_file_are_kept_and_reported(routing_file: Path) -> None:
    routing_file.write_text(json.dumps({"roles": {"review": ["gone", "reader"]}}))
    data = roster.grid(_cfg())
    review = next(row for row in data["roles"] if row["role"] == "review")
    assert review["order"] == ["reader"]
    assert data["warnings"] == ["Reviews code: gone not configured, kept in routing.json and ignored"]


def test_the_cli_sets_shows_and_resets(
    routing_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from faraday_ops import cli

    monkeypatch.setattr(cli.config_mod, "load", lambda *_a, **_k: _cfg())
    assert cli.main(["roster", "set", "review", "reader"]) == 0
    assert "Reviews code: reader" in capsys.readouterr().out
    assert cli.main(["roster"]) == 0
    assert "Reviews code (review), your list: reader" in capsys.readouterr().out
    assert cli.main(["roster", "reset", "review"]) == 0
    assert "back to Faraday's default" in capsys.readouterr().out
    assert cli.main(["roster", "set", "review", "ghost"]) == 1
