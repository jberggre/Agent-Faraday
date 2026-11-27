"""Self-build acceptance runs model-written code, so it runs in a sandbox."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import rails, self_build
from faraday_ops.workbench import sandbox as workbench_sandbox


def bare_shift(root: Path, tmp_path: Path, acceptance=()) -> self_build.Shift:
    cfg = {"data_dir": str(tmp_path / "data")}
    return self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-26",
        date="2026-11-26",
        settings=self_build.settings(cfg),
        budget=rails.Budget(),
        limits=rails.Limits(),
        cfg=cfg,
        journal=tmp_path / "journal.jsonl",
        acceptance_defaults=[list(command) for command in acceptance],
    )


def test_bwrap_argv_hides_home_and_network(tmp_path, monkeypatch):
    monkeypatch.setattr(workbench_sandbox, "available", lambda: True)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    env = self_build._acceptance_env(worktree)

    argv = self_build.sandbox_argv(["python", "-m", "pytest"], worktree, env)

    assert argv is not None
    assert argv[0].endswith("bwrap")
    assert "--unshare-all" in argv
    assert "--share-net" not in argv
    at = argv.index("--bind")
    assert argv[at : at + 3] == ["--bind", str(worktree.resolve()), str(worktree.resolve())]
    assert str(Path.home()) not in argv
    assert argv[-3:] == ["python", "-m", "pytest"]
    assert "DBUS_SESSION_BUS_ADDRESS" not in env
    assert "XDG_RUNTIME_DIR" not in env
    assert env["HOME"] == "/tmp"


def test_systemd_argv_is_the_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(workbench_sandbox, "available", lambda: False)
    monkeypatch.setattr(self_build, "_systemd_sandbox_usable", lambda: True)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    env = self_build._acceptance_env(worktree)

    argv = self_build.sandbox_argv(["python", "-c", "1"], worktree, env, timeout_s=90)

    assert argv is not None
    assert argv[:3] == ["systemd-run", "--user", "--wait"]
    joined = " ".join(argv)
    for prop in (
        "PrivateNetwork=yes",
        "ProtectHome=tmpfs",
        "NoNewPrivileges=yes",
        f"BindPaths={worktree.resolve()}",
        "RuntimeMaxSec=90",
    ):
        assert prop in joined
    assert "--setenv=DBUS_SESSION_BUS_ADDRESS" not in joined
    assert argv[-4:] == ["--", "python", "-c", "1"]


def test_run_acceptance_refuses_without_a_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(workbench_sandbox, "available", lambda: False)
    monkeypatch.setattr(self_build, "_systemd_sandbox_usable", lambda: False)
    calls: list = []
    monkeypatch.setattr(self_build.subprocess, "run", lambda *a, **k: calls.append(a))
    worktree = tmp_path / "wt"
    worktree.mkdir()
    shift = bare_shift(worktree, tmp_path, acceptance=[["python", "-c", "print(1)"]])

    outcome = self_build.run_acceptance(shift, worktree, {"id": "X", "acceptance": []})

    assert outcome["ok"] is False
    assert "no sandbox" in outcome["reason"]
    assert calls == []


def test_run_acceptance_runs_every_command_through_the_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(workbench_sandbox, "available", lambda: True)
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(self_build.subprocess, "run", fake_run)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    shift = bare_shift(worktree, tmp_path, acceptance=[["python", "-m", "pytest", "-q", "tests"]])

    outcome = self_build.run_acceptance(
        shift, worktree, {"id": "X", "acceptance": [["python", "-c", "1"]]}, fix_lint=False
    )

    assert outcome["ok"] is True
    assert len(seen) == 2
    for argv in seen:
        assert argv[0].endswith("bwrap")
        assert "--unshare-all" in argv


@pytest.mark.skipif(not workbench_sandbox.available(), reason="bubblewrap is not usable here")
def test_acceptance_cannot_see_files_outside_the_worktree_or_the_bus(tmp_path):
    secret = tmp_path / "secret.env"
    secret.write_text("TOKEN=1\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    probe = (
        "import os, sys\n"
        f"sys.exit(3 if os.path.exists({str(secret)!r}) else "
        "4 if 'DBUS_SESSION_BUS_ADDRESS' in os.environ else 0)\n"
    )
    shift = bare_shift(worktree, tmp_path, acceptance=[["python", "-c", probe]])

    outcome = self_build.run_acceptance(
        shift, worktree, {"id": "X", "acceptance": []}, fix_lint=False
    )

    assert outcome["ok"] is True, outcome
