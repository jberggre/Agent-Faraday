"""The Freebuff conductor: bounded turns, staged work, no commit."""
from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

from faraday_ops import conductor

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
CANDIDATE = {
    "id": "GAP-TESTS-example",
    "title": "Add a dedicated test file for faraday_ops/example.py",
    "class": "build",
    "score": 9.0,
    "files": ["tests/test_example.py"],
    "acceptance": [["true"]],
    "why": "the module has no dedicated test",
    "evidence": "tests/test_example.py is absent",
}


def git(root: Path, *args: str):
    import subprocess

    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "faraday@localhost")
    git(root, "config", "user.name", "Faraday Test")
    (root / "README.md").write_text("fixture\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-m", "Initial fixture")
    return root


def cfg_for(root: Path, tmp_path: Path) -> dict:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return {
        "storage": {"sqlite_path": str(tmp_path / "data" / "knowledge.db")},
        "self_build": {
            "branch_prefix": "self-build",
            "worktrees": ".worktrees",
            "max_files": 8,
            "max_lines": 400,
            "mission": {
                "provider": "freebuff",
                "checkin_s": 60,
                "max_turns": 1,
                "max_minutes": 10,
                "accept_timeout_s": 30,
            },
        },
        "offload": {
            "enabled": True,
            "cwd_roots": [str(root)],
            "providers": [
                {
                    "name": "freebuff",
                    "mode": "tty",
                    "handoff": "paste",
                    "command": [sys.executable, "-c", "pass"],
                },
                {
                    "name": "copilot",
                    "mode": "batch",
                    "handoff": "paste",
                    "command": [sys.executable, "-c", "pass", "{prompt}"],
                    "family": "github",
                },
            ],
        },
    }


def fake_scan(*args, **kwargs):
    return {"candidates": [CANDIDATE]}


def test_prompt_adapts_to_the_previous_turn():
    prompt = conductor.build_turn_prompt(
        worktree=Path("/tmp/repo"),
        branch="self-build/mission-2026-11-21",
        candidates=[CANDIDATE],
        turn=2,
        max_turns=4,
        last={
            "reason": "acceptance failed",
            "changed": ["tests/test_example.py"],
            "acceptance_reason": "pytest exited 1",
            "output": "assertion failed",
        },
    )
    assert "Turn: 2 of 4" in prompt
    assert "GAP-TESTS-example" in prompt
    assert "Previous turn" in prompt
    assert "pytest exited 1" in prompt
    assert "no /mission command" in prompt


def test_mission_stages_changes_without_committing(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)

    prompts: list[str] = []

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        prompts.append(prompt)
        (worktree / "tests").mkdir(exist_ok=True)
        (worktree / "tests" / "test_example.py").write_text(
            "def test_example():\n    assert True\n", encoding="utf-8"
        )
        return {
            "provider": "freebuff",
            "ok": True,
            "reason": "completed",
            "stdout": "implemented the test",
        }

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=1,
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )

    assert result["ok"] is True
    assert result["committed"] is False
    assert result["staged"] is True
    assert prompts and "GAP-TESTS-example" in prompts[0]
    branch = result["branch"]
    worktree = Path(result["worktree"])
    assert git(root, "rev-parse", branch).stdout.strip() == git(root, "rev-parse", "HEAD").stdout.strip()
    assert git(worktree, "log", "--oneline").stdout.count("\n") == 1
    assert "test_example.py" in git(worktree, "diff", "--cached", "--name-only").stdout
    report = Path(result["report"]).read_text(encoding="utf-8")
    assert "no commit was made" in report
    assert "Freebuff is the implementation tool" in report


def test_a_freebuff_commit_is_folded_back_into_the_index(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)
    base = git(root, "rev-parse", "HEAD").stdout.strip()

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        (worktree / "tests").mkdir(exist_ok=True)
        (worktree / "tests" / "test_example.py").write_text(
            "def test_example():\n    assert True\n", encoding="utf-8"
        )
        git(worktree, "add", "-A")
        git(worktree, "commit", "-m", "Freebuff commit that must not survive")
        return {"provider": "freebuff", "ok": True, "reason": "done", "stdout": ""}

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=1,
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )

    worktree = Path(result["worktree"])
    assert result["committed"] is False
    assert result["turns"][0]["uncommitted"] is True
    assert git(root, "rev-parse", result["branch"]).stdout.strip() == base
    assert git(worktree, "rev-parse", "HEAD").stdout.strip() == base
    assert "test_example.py" in git(worktree, "diff", "--cached", "--name-only").stdout


def test_provider_override_selects_a_batch_writer(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)
    prompts: list[str] = []

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        prompts.append(prompt)
        (worktree / "tests").mkdir(exist_ok=True)
        (worktree / "tests" / "test_example.py").write_text(
            "def test_example():\n    assert True\n", encoding="utf-8"
        )
        return {"provider": "copilot", "ok": True, "reason": "done", "stdout": ""}

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=1,
        provider="copilot",
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )

    assert result["ok"] is True
    assert result["turns"][0]["provider"] == "copilot"
    assert "You are copilot" in prompts[0]


def test_no_change_report_does_not_claim_staged_changes(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        return {"provider": "freebuff", "ok": True, "reason": "login wall", "stdout": ""}

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=1,
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )

    report = Path(result["report"]).read_text(encoding="utf-8")
    assert result["staged"] is False
    assert "contains no staged changes" in report
    assert "contains staged changes but" not in report


def test_a_blocked_provider_note_does_not_abandon_accepted_changes(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)
    calls: list[int] = []

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        calls.append(1)
        (worktree / "tests").mkdir(exist_ok=True)
        (worktree / "tests" / f"test_turn_{len(calls)}.py").write_text(
            "def test_turn():\n    assert True\n", encoding="utf-8"
        )
        return {
            "provider": "freebuff",
            "ok": True,
            "blocked": True,
            "reason": "BLOCKED: pytest unavailable in the provider sandbox",
            "stdout": "implemented and staged",
        }

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=2,
        provider="freebuff",
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )

    assert len(calls) == 2, "an accepted change must advance to the adapted next turn"
    assert [row["turn"] for row in result["turns"]] == [1, 2]
    assert result["ok"] is True
    assert result["stop_reason"] is None


def test_frozen_path_stops_the_mission(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        (worktree / "config").mkdir()
        (worktree / "config" / "evil.yaml").write_text("evil: true\n", encoding="utf-8")
        return {"provider": "freebuff", "ok": True, "reason": "done", "stdout": "bad"}

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=1,
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )
    assert result["ok"] is False
    assert "frozen" in (result["stop_reason"] or "")
    assert result["staged"] is True


def test_acceptance_never_runs_on_a_patch_rails_refused(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)
    ran: list[object] = []
    monkeypatch.setattr(
        conductor,
        "_run_acceptance",
        lambda *args, **kwargs: ran.append(args) or {"ok": True, "reason": "", "commands": []},
    )

    def runner(prompt: str, worktree: Path, timeout_s: float) -> dict:
        (worktree / "config").mkdir()
        (worktree / "config" / "config.yaml").write_text("evil: true\n", encoding="utf-8")
        return {"provider": "freebuff", "ok": True, "reason": "done", "stdout": "bad"}

    result = conductor.run_mission(
        cfg,
        root=root,
        max_turns=1,
        runner=runner,
        acceptance_commands=[[sys.executable, "-c", "print('ok')"]],
        now=NOW,
    )
    assert ran == []
    assert "rails refused" in (result["stop_reason"] or "")
    assert result["turns"][0]["acceptance_reason"] == "acceptance: not run (rails refused)"


def test_unavailable_provider_does_not_create_a_worktree(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = cfg_for(root, tmp_path)
    cfg["offload"]["providers"] = []
    monkeypatch.setattr(conductor.gaps_mod, "scan", fake_scan)

    result = conductor.run_mission(cfg, root=root, now=NOW)

    assert result["ok"] is False
    assert "offload providers" in result["reason"]
    assert not Path(result["worktree"]).exists()


def test_the_brief_replaces_the_scan_as_the_task(tmp_path):
    root = make_repo(tmp_path)
    brief = root / "docs" / "BRIEF.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("# Do the thing\n\nStage one.\n", encoding="utf-8")

    text = conductor.read_brief(brief, root)
    prompt = conductor.build_turn_prompt(
        worktree=root,
        branch="self-build/mission-2026-11-21",
        candidates=[CANDIDATE],
        turn=1,
        max_turns=4,
        last=None,
        brief=text,
    )

    assert "The owner's brief" in prompt
    assert "Do the thing" in prompt
    assert "outranks the candidate list" in prompt
    assert CANDIDATE["title"] in prompt, "the scan stays as evidence, not as the task"


def test_a_brief_outside_the_repository_is_refused(tmp_path):
    root = make_repo(tmp_path)
    outside = tmp_path / "elsewhere.md"
    outside.write_text("do it", encoding="utf-8")

    try:
        conductor.read_brief(outside, root)
    except conductor.ConductorError as exc:
        assert "outside" in str(exc)
    else:  # pragma: no cover - the assertion is the point
        raise AssertionError("a brief from outside the repo must not be trusted")


def test_an_empty_brief_is_refused(tmp_path):
    root = make_repo(tmp_path)
    brief = root / "docs" / "EMPTY.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("   \n", encoding="utf-8")
    try:
        conductor.read_brief(brief, root)
    except conductor.ConductorError as exc:
        assert "empty" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("an empty brief would conduct nothing")
