"""One unattended shift, offline: worktrees, rails, acceptance, review, merge.

The agent is a function here, so the suite proves the whole state machine without
a network, a quota or an account. The shipped config decides which real CLI
agents are used; this file decides whether the machine around them is honest.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops import self_build
from faraday_ops.workbench import sandbox as workbench_sandbox

# These tests exercise the default data directory, so the suite-wide per-test one is not applied.
pytestmark = pytest.mark.uses_default_data_dir

REPO = Path(__file__).resolve().parent.parent

GOOD_DIFF = """diff --git a/tests/new_test.py b/tests/new_test.py
new file mode 100644
--- /dev/null
+++ b/tests/new_test.py
@@ -0,0 +1,2 @@
+def test_ok():
+    assert True
"""

FROZEN_DIFF = """diff --git a/config/evil.yaml b/config/evil.yaml
new file mode 100644
--- /dev/null
+++ b/config/evil.yaml
@@ -0,0 +1 @@
+evil: true
"""


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "faraday@localhost")
    git(root, "config", "user.name", "Faraday Test")
    git(root, "config", "core.hooksPath", ".githooks")
    shutil.copytree(REPO / ".githooks", root / ".githooks")
    (root / ".gitignore").write_text(".faraday/\n.worktrees/\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "keep.txt").write_text("keep\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-m", "Initial checkout")
    return root


def make_cfg(root: Path, tmp_path: Path, *, attempts: int = 1) -> dict:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return {
        "storage": {"sqlite_path": str(data / "knowledge.db")},
        "self_build": {
            "work_hours": 1,
            "max_items": 3,
            "max_handoffs": 10,
            "attempts_per_provider": attempts,
            "proposers": ["fake"],
            "reviewers": ["reviewer"],
            "accept_timeout_s": 60,
            "heartbeat_s": 3600,
            "keep_worktrees": False,
            "telegram_env_file": str(tmp_path / "missing.env"),
        },
        "offload": {
            "enabled": True,
            "cwd_roots": [str(root)],
            "providers": [
                {
                    "name": "fake",
                    "mode": "batch",
                    "command": [sys.executable, "-c", "print('unused')", "{prompt}"],
                    "read_only": True,
                    "family": "author",
                },
                {
                    "name": "reviewer",
                    "mode": "batch",
                    "command": [sys.executable, "-c", "print('unused')", "{prompt}"],
                    "read_only": True,
                    "family": "reviewer",
                },
            ],
        },
    }


class Recorder:
    delivers = False

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def item(
    *,
    acceptance=None,
    files=("tests/new_test.py",),
    item_id: str = "SB-T1",
    title: str = "Add a new test file",
) -> dict:
    return {
        "id": item_id,
        "title": title,
        "class": "build",
        "score": 9.0,
        "files": list(files),
        "acceptance": acceptance
        if acceptance is not None
        else [[sys.executable, "-c", "print('ok')"]],
        "why": "unit test item",
        "plan": "# Plan\n\nThe smallest change that proves the machine.",
        "evidence": "unit test",
    }


def agent_for(diff: str, verdict: str = "VERDICT: APPROVE", reply: str | None = None):
    def call(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            return {"ok": True, "stdout": f"Reviewed.\n{verdict}", "reason": "completed"}
        if reply is not None:
            return {"ok": True, "stdout": reply, "reason": "completed"}
        return {"ok": True, "stdout": f"```diff\n{diff}```", "reason": "completed"}

    return call


def run(root: Path, cfg: dict, *, agent, item_spec, acceptance_defaults=(), notifier=None):
    return self_build.run_shift(
        cfg,
        root=root,
        items=[item_spec],
        do_preflight=False,
        agent=agent,
        notifier=notifier or Recorder(),
        acceptance_defaults=list(acceptance_defaults),
    )


def test_an_accepted_item_records_the_full_state_machine(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = run(root, cfg, agent=agent_for(GOOD_DIFF), item_spec=item())

    states = [entry["state"] for entry in result["results"][0]["transitions"]]
    assert states == ["proposed", "planned", "handed_off", "applied", "verified", "landed"]
    assert result["results"][0]["state"] == "landed"


def test_an_accepted_patch_lands_on_the_night_branch_and_not_on_main(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = run(root, cfg, agent=agent_for(GOOD_DIFF), item_spec=item())

    assert result["landed"] == 1, result
    branch = result["branch"]
    assert git(root, "show", f"{branch}:tests/new_test.py").returncode == 0
    assert git(root, "show", "HEAD:tests/new_test.py").returncode != 0

    body = git(root, "log", "--format=%B", branch).stdout
    assert "Co-Authored-By" not in body
    assert "Generated with" not in body
    assert "Add a new test file" in body
    report = git(
        root, "show", f"{branch}:docs/self-build/RUN-{result['date']}.md"
    ).stdout
    assert "| `SB-T1` | landed |" in report
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"outcome": "landed"' in journal


def test_a_frozen_path_is_quarantined_before_anything_merges(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = run(root, cfg, agent=agent_for(FROZEN_DIFF), item_spec=item(files=("config/evil.yaml",)))

    assert result["landed"] == 0
    assert result["results"][0]["outcome"] == "rejected"
    assert "rails" in result["results"][0]["reason"]
    branch = result["branch"]
    assert git(root, "show", f"{branch}:config/evil.yaml").returncode != 0


def test_failing_acceptance_is_retried_then_blocked(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path, attempts=1)

    failing = [[sys.executable, "-c", "import sys; sys.exit(3)"]]
    result = run(root, cfg, agent=agent_for(GOOD_DIFF), item_spec=item(acceptance=failing))

    assert result["landed"] == 0
    assert result["results"][0]["outcome"] == "blocked"
    assert "exited 3" in result["results"][0]["reason"]
    report = git(
        root, "show", f"{result['branch']}:docs/self-build/RUN-{result['date']}.md"
    ).stdout
    assert "| `SB-T1` | blocked |" in report
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"outcome": "blocked"' in journal


def test_a_same_family_reviewer_is_not_a_second_opinion(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    cfg["offload"]["providers"].append(
        {
            "name": "same_family",
            "mode": "batch",
            "command": [sys.executable, "-c", "print('unused')", "{prompt}"],
            "read_only": True,
            "family": "author",
        }
    )
    cfg["self_build"]["reviewers"] = ["same_family"]
    called: list[str] = []

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        called.append(provider)
        return {"ok": True, "stdout": f"```diff\n{GOOD_DIFF}```", "reason": "completed"}

    result = run(root, cfg, agent=agent, item_spec=item())

    assert called == ["fake"]
    assert result["landed"] == 0
    assert result["results"][0]["outcome"] == "blocked"
    assert "unreviewed" in result["results"][0]["reason"]
    item_branch = result["results"][0]["branch"]
    assert git(root, "show", f"{item_branch}:tests/new_test.py").returncode == 0
    assert git(root, "show", f"{result['branch']}:tests/new_test.py").returncode != 0
    assert result["results"][0]["state"] == "blocked"


def test_a_rejected_review_keeps_the_commit_off_the_night_branch(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = run(
        root,
        cfg,
        agent=agent_for(GOOD_DIFF, verdict="VERDICT: REJECT too broad"),
        item_spec=item(),
    )

    assert result["landed"] == 0
    assert result["results"][0]["outcome"] == "rejected"
    assert "too broad" in result["results"][0]["reason"]
    night = result["branch"]
    assert git(root, "show", f"{night}:tests/new_test.py").returncode != 0
    item_branch = result["results"][0]["branch"]
    assert git(root, "show", f"{item_branch}:tests/new_test.py").returncode == 0
    report = git(
        root, "show", f"{night}:docs/self-build/RUN-{result['date']}.md"
    ).stdout
    assert "| `SB-T1` | rejected |" in report
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"outcome": "rejected"' in journal


def test_a_reply_without_a_diff_is_not_applied(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = run(root, cfg, agent=agent_for("", reply="I would rather explain."), item_spec=item())

    assert result["landed"] == 0
    assert result["results"][0]["outcome"] == "blocked"
    assert "diff block" in result["results"][0]["reason"]


def test_models_share_a_markdown_log_across_the_shift(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    prompts: list[str] = []

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        prompts.append(prompt)
        if "You are the independent reviewer" in prompt:
            return {
                "ok": True,
                "ran": True,
                "stdout": "Reviewed.\nNOTES: reviewer says the fixture is closed\n"
                "VERDICT: APPROVE",
                "reason": "completed",
            }
        return {
            "ok": True,
            "ran": True,
            "stdout": "```diff\n" + GOOD_DIFF + "```\n"
            "NOTES: proposer says keep the winding consistent",
            "reason": "completed",
        }

    result = run(root, cfg, agent=agent, item_spec=item())

    assert result["landed"] == 1
    doc = git(
        root, "show", f"{result['branch']}:docs/self-build/SHIFT-{result['date']}.md"
    ).stdout
    assert "## Goal" in doc
    assert "proposer says keep the winding consistent" in doc
    assert "reviewer says the fixture is closed" in doc
    assert "Faraday night shift finished" in doc

    reviewer_prompt = next(
        prompt for prompt in prompts if "You are the independent reviewer" in prompt
    )
    assert "proposer says keep the winding consistent" in reviewer_prompt
    assert "NOTES:" in prompts[0]


def test_the_goal_survives_a_long_log(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    shift = self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-21",
        date="2026-11-21",
        settings=self_build.settings(cfg),
        budget=self_build.rails.Budget(),
        limits=self_build.rails.Limits(),
        cfg=cfg,
        night_log=tmp_path / "NIGHT.md",
    )
    self_build.start_night_log(shift, [item()])
    self_build.append_night_note(shift, "proposer", "fake", "first")
    shift.night_log.write_text(
        shift.night_log.read_text(encoding="utf-8") + ("filler note\n" * 400), encoding="utf-8"
    )
    self_build.append_night_note(shift, "reviewer", "fake", "latest note")

    window = self_build.read_night_log(shift, 500)

    assert "## Goal" in window
    assert "latest note" in window
    assert "Ground rules" in window


def test_a_retry_reuses_the_item_branch_left_by_a_failed_attempt(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    first = run(
        root,
        cfg,
        agent=agent_for(GOOD_DIFF, reply="no patch today"),
        item_spec=item(),
    )
    assert first["landed"] == 0

    second = run(root, cfg, agent=agent_for(GOOD_DIFF), item_spec=item())

    assert second["landed"] == 1, second
    assert git(
        root, "show", f"{second['branch']}:tests/new_test.py"
    ).returncode == 0


def test_a_restart_keeps_one_header_and_the_whole_history(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    shift = self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-21",
        date="2026-11-21",
        settings=self_build.settings(cfg),
        budget=self_build.rails.Budget(),
        limits=self_build.rails.Limits(),
        cfg=cfg,
        night_log=tmp_path / "NIGHT.md",
        journal=tmp_path / "journal.jsonl",
    )
    self_build.start_night_log(shift, [item()])
    self_build.append_night_note(shift, "proposer", "fake", "a note from before the restart")

    self_build.start_night_log(shift, [item()])

    text = shift.night_log.read_text(encoding="utf-8")
    assert text.count("# Night shift — 2026-11-21") == 1
    assert text.count("## Goal") == 1
    assert "a note from before the restart" in text
    assert "Shift restarted with 1 item(s): SB-T1" in text


def test_preflight_measures_without_running_the_lint_autofixer(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    shift = self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-21",
        date="2026-11-21",
        settings=self_build.settings(cfg),
        budget=self_build.rails.Budget(),
        limits=self_build.rails.Limits(),
        cfg=cfg,
        notifier=Recorder(),
    )
    seen: dict[str, bool] = {}

    def fake_run_acceptance(shift, worktree, item, *, fix_lint=True):
        seen["fix_lint"] = fix_lint
        return {"ok": True, "reason": "measured", "runs": []}

    monkeypatch.setattr(self_build, "run_acceptance", fake_run_acceptance)

    report = self_build.preflight(shift)

    assert report["baseline"]["ok"] is True
    assert seen["fix_lint"] is False


def test_a_shift_can_be_disabled_without_creating_a_branch(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    cfg["self_build"]["enabled"] = False

    result = self_build.run_shift(
        cfg,
        root=root,
        items=[item()],
        do_preflight=False,
        agent=agent_for(GOOD_DIFF),
        notifier=Recorder(),
        acceptance_defaults=[],
    )

    assert result["ok"] is True
    assert result["results"] == []
    assert "enabled" in result["reason"]
    assert not (root / ".worktrees").exists()


def test_the_handoff_budget_is_checked_before_the_next_handoff(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path, attempts=2)
    cfg["self_build"]["max_handoffs"] = 1
    calls: list[str] = []

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        calls.append(prompt)
        return {
            "ok": True,
            "ran": True,
            "stdout": "no diff",
            "reason": "completed",
        }

    result = run(root, cfg, agent=agent, item_spec=item())

    assert len(calls) == 1
    assert result["results"][0]["outcome"] == "blocked"
    assert "handoff budget spent" in result["results"][0]["reason"]
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"event": "budget_stop"' in journal


def test_three_consecutive_failures_stop_before_a_fourth_item(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path, attempts=1)
    items = [item(item_id=f"SB-T{number}") for number in range(1, 5)]
    recorder = Recorder()

    result = self_build.run_shift(
        cfg,
        root=root,
        items=items,
        do_preflight=False,
        agent=agent_for(""),
        notifier=recorder,
        acceptance_defaults=[],
    )

    assert [entry["outcome"] for entry in result["results"]] == [
        "blocked",
        "blocked",
        "blocked",
    ]
    assert "3 consecutive" in result["stopped"]
    finished = [message for message in recorder.messages if "Faraday night shift finished" in message]
    assert len(finished) == 1
    assert "3 consecutive" in finished[0]


def test_a_mid_run_kill_file_stops_before_the_next_item(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    stop = self_build.config_mod.data_dir(cfg) / "NIGHTSHIFT_STOP"
    stop.parent.mkdir(parents=True, exist_ok=True)
    items = [item(item_id="SB-T1"), item(item_id="SB-T2")]

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            return {"ok": True, "stdout": "VERDICT: APPROVE", "reason": "completed"}
        stop.write_text("stop after this item\n", encoding="utf-8")
        return {"ok": True, "stdout": f"```diff\n{GOOD_DIFF}```", "reason": "completed"}

    result = self_build.run_shift(
        cfg,
        root=root,
        items=items,
        do_preflight=False,
        agent=agent,
        notifier=Recorder(),
        acceptance_defaults=[],
    )

    assert [entry["id"] for entry in result["results"]] == ["SB-T1"]
    assert result["results"][0]["outcome"] == "landed"
    assert git(root, "show", f"{result['branch']}:tests/new_test.py").returncode == 0
    assert not (root / ".worktrees" / "item-SB-T2").exists()
    assert "stop_file" in (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")


def test_a_stop_file_before_the_first_item_ends_the_shift(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    stop = self_build.config_mod.data_dir(cfg) / "NIGHTSHIFT_STOP"
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("", encoding="utf-8")

    result = self_build.run_shift(
        cfg,
        root=root,
        items=[item(item_id="SB-T1"), item(item_id="SB-T2")],
        do_preflight=False,
        agent=agent_for(GOOD_DIFF),
        notifier=Recorder(),
        acceptance_defaults=[],
    )

    assert result["results"] == []
    assert result["stopped"] == "stop file: NIGHTSHIFT_STOP"
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"event": "stop_file"' in journal


def test_the_existing_stop_name_also_stops_the_shift(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    stop = self_build.config_mod.data_dir(cfg) / "STOP"
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("", encoding="utf-8")

    result = self_build.run_shift(
        cfg,
        root=root,
        items=[item()],
        do_preflight=False,
        agent=agent_for(GOOD_DIFF),
        notifier=Recorder(),
        acceptance_defaults=[],
    )

    assert result["results"] == []
    assert result["stopped"] == "stop file: STOP"


def test_default_acceptance_runs_all_three_repository_gates():
    commands = [" ".join(command) for command in self_build.default_acceptance()]

    assert any("ruff check" in command for command in commands)
    assert any("pytest" in command for command in commands)
    assert any("agents --lint" in command for command in commands)


def test_one_shift_lands_quarantines_and_stops_without_leaking_item_worktrees(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    recorder = Recorder()
    recorder.delivers = True
    stop = self_build.config_mod.data_dir(cfg) / "NIGHTSHIFT_STOP"
    stop.parent.mkdir(parents=True, exist_ok=True)
    items = [
        item(item_id="SB-LAND"),
        item(item_id="SB-RAIL", files=("config/evil.yaml",)),
        item(item_id="SB-NEVER"),
    ]
    baseline = git(root, "rev-parse", "HEAD").stdout.strip()

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            return {"ok": True, "stdout": "VERDICT: APPROVE", "reason": "completed"}
        if "## Item\n\nSB-RAIL" in prompt:
            stop.write_text("stop after the rail trip\n", encoding="utf-8")
            return {"ok": True, "stdout": f"```diff\n{FROZEN_DIFF}```", "reason": "completed"}
        return {"ok": True, "stdout": f"```diff\n{GOOD_DIFF}```", "reason": "completed"}

    result = self_build.run_shift(
        cfg,
        root=root,
        items=items,
        do_preflight=False,
        agent=agent,
        notifier=recorder,
        acceptance_defaults=[],
    )

    assert [entry["outcome"] for entry in result["results"]] == ["landed", "rejected"]
    assert [entry["state"] for entry in result["results"]] == ["landed", "rejected"]
    assert [entry["state"] for entry in result["results"][1]["transitions"]] == [
        "proposed",
        "planned",
        "handed_off",
        "applied",
        "rejected",
    ]
    assert git(root, "rev-parse", "--verify", result["branch"]).returncode == 0
    assert git(root, "show", f"{result['branch']}:tests/new_test.py").returncode == 0
    assert git(root, "show", f"{result['branch']}:config/evil.yaml").returncode != 0
    assert not (root / ".worktrees" / "item-SB-LAND").exists()
    assert not (root / ".worktrees" / "item-SB-RAIL").exists()
    assert not (root / ".worktrees" / "item-SB-NEVER").exists()
    assert "item-SB-" not in git(root, "worktree", "list", "--porcelain").stdout
    queue = self_build.needs_owner_mod.queue_path(cfg).read_text(encoding="utf-8")
    assert "Self-build item SB-RAIL tripped the rails" in queue
    assert '"notified": true' in queue
    assert len([message for message in recorder.messages if "Rail tripped" in message]) == 1
    assert git(root, "rev-parse", "HEAD").stdout.strip() == baseline
    assert git(root, "status", "--porcelain").stdout.strip() == ""


def test_a_stop_file_ends_the_quota_wait_and_is_recorded(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    shift = self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-21",
        date="2026-11-21",
        settings=self_build.settings(cfg),
        budget=self_build.rails.Budget(),
        limits=self_build.rails.Limits(),
        cfg=cfg,
        night_log=tmp_path / "NIGHT.md",
        journal=tmp_path / "journal.jsonl",
    )
    self_build.start_night_log(shift, [item()])
    monkeypatch.setattr(
        self_build.offload_mod, "usage", lambda cfg: {"runs": 9, "daily_cap": 9}
    )
    monkeypatch.setattr(self_build, "seconds_to_quota_reset", lambda now: 3600.0)
    stop = self_build.config_mod.data_dir(cfg) / "NIGHTSHIFT_STOP"
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("", encoding="utf-8")

    assert self_build.wait_for_quota(shift) == 0.0

    assert shift.stop.is_set()
    text = shift.night_log.read_text(encoding="utf-8")
    assert "Stop file NIGHTSHIFT_STOP ended the quota wait; no handoff was made." in text
    records = [
        json.loads(line)
        for line in (tmp_path / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        row["event"] == "quota_wait_stopped" and row["reason"] == "stop file"
        for row in records
    )


def test_a_woken_shift_still_applies_the_rails(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    monkeypatch.setattr(
        self_build.offload_mod, "usage", lambda cfg: {"runs": 9, "daily_cap": 9}
    )
    monkeypatch.setattr(self_build, "seconds_to_quota_reset", lambda now: 0.05)

    result = run(
        root,
        cfg,
        agent=agent_for(FROZEN_DIFF),
        item_spec=item(files=("config/evil.yaml",)),
    )

    assert result["results"][0]["outcome"] == "rejected"
    doc = git(
        root, "show", f"{result['branch']}:docs/self-build/SHIFT-{result['date']}.md"
    ).stdout
    assert "Quota window reset; the shift resumes and re-checks every rail" in doc
    assert "quarantined SB-T1" in doc
    order = [doc.index("Quota window reset"), doc.index("quarantined SB-T1")]
    assert order == sorted(order)


def file_cfg(root: Path, tmp_path: Path) -> dict:
    cfg = make_cfg(root, tmp_path)
    cfg["offload"]["providers"].append(
        {
            "name": "filer",
            "mode": "batch",
            "command": [sys.executable, "-c", "print('unused')", "{prompt}"],
            "read_only": True,
            "family": "local",
            "counts_against_cap": False,
            "proposal": "file",
        }
    )
    cfg["self_build"]["proposers"] = ["filer"]
    cfg["self_build"]["reviewers"] = ["reviewer"]
    return cfg


def test_a_full_file_proposal_is_synthesized_and_lands(tmp_path):
    root = make_repo(tmp_path)
    cfg = file_cfg(root, tmp_path)
    content = "def test_ok():\n    assert True\n"

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            return {
                "ok": True,
                "ran": True,
                "stdout": "NOTES: reviewed the synthesized patch\nVERDICT: APPROVE",
                "reason": "completed",
            }
        return {
            "ok": True,
            "ran": True,
            "stdout": "```file path=tests/new_test.py\n"
            + content
            + "```\nNOTES: wrote the whole file, not a patch",
            "reason": "completed",
        }

    result = run(root, cfg, agent=agent, item_spec=item())

    assert result["landed"] == 1, result
    assert git(root, "show", f"{result['branch']}:tests/new_test.py").stdout == content
    doc = git(
        root, "show", f"{result['branch']}:docs/self-build/SHIFT-{result['date']}.md"
    ).stdout
    assert "wrote the whole file, not a patch" in doc
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert "proposal_synthesized" in journal


def test_safe_lint_fixes_are_applied_before_the_gates(tmp_path):
    root = make_repo(tmp_path)
    cfg = file_cfg(root, tmp_path)
    content = "import sys\nimport os\n\ndef test_ok():\n    assert sys.version\n    assert os.sep\n"

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            return {
                "ok": True,
                "ran": True,
                "stdout": "VERDICT: APPROVE",
                "reason": "completed",
            }
        return {
            "ok": True,
            "ran": True,
            "stdout": "```file path=tests/new_test.py\n"
            + content
            + "```\nNOTES: unsorted imports on purpose",
            "reason": "completed",
        }

    result = run(
        root,
        cfg,
        agent=agent,
        item_spec=item(
            acceptance=([[sys.executable, "-m", "ruff", "check", "tests/new_test.py"]])
        ),
    )

    assert result["landed"] == 1, result
    fixed = git(root, "show", f"{result['branch']}:tests/new_test.py").stdout
    assert fixed.startswith("import os\nimport sys\n")
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert "lint_autofix" in journal


def test_a_file_prompt_carries_the_source_module_as_read_only_context(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    (root / "faraday_ops").mkdir(exist_ok=True)
    (root / "faraday_ops" / "config.py").write_text(
        "SOURCE_MARKER = True\n", encoding="utf-8"
    )
    shift = self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-21",
        date="2026-11-21",
        settings=self_build.settings(cfg),
        budget=self_build.rails.Budget(),
        limits=self_build.rails.Limits(),
        cfg=cfg,
        night_log=tmp_path / "NIGHT.md",
        journal=tmp_path / "journal.jsonl",
    )
    self_build.start_night_log(shift, [item()])

    prompt = self_build.build_file_prompt(
        shift, item(files=("tests/test_config.py",)), root, ""
    )

    assert "## Source context" in prompt
    assert "faraday_ops/config.py" in prompt
    assert "SOURCE_MARKER" in prompt
    assert "Only these paths may change: tests/test_config.py" in prompt


def test_a_file_block_becomes_a_patch_that_applies(tmp_path):
    root = make_repo(tmp_path)

    files, problem = self_build.extract_files(
        "```file path=tests/x.py\nline one\nline two\n```\n", ["tests/x.py"]
    )
    assert problem == ""
    diff = self_build.synthesize_patch(root, files)
    ok, why = self_build.apply_diff(root, diff)
    assert ok, why
    assert (root / "tests" / "x.py").read_text(encoding="utf-8") == "line one\nline two\n"

    files, problem = self_build.extract_files(
        "```file path=tests/x.py\nline one\nline three\n```\n", ["tests/x.py"]
    )
    diff = self_build.synthesize_patch(root, files)
    ok, why = self_build.apply_diff(root, diff)
    assert ok, why
    assert (root / "tests" / "x.py").read_text(encoding="utf-8") == "line one\nline three\n"


def test_a_full_file_proposal_outside_the_leash_is_quarantined(tmp_path):
    root = make_repo(tmp_path)
    cfg = file_cfg(root, tmp_path)
    recorder = Recorder()
    recorder.delivers = True

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        return {
            "ok": True,
            "ran": True,
            "stdout": "```file path=config/evil.yaml\nevil: true\n```\nNOTES: tried anyway",
            "reason": "completed",
        }

    result = run(
        root,
        cfg,
        agent=agent,
        item_spec=item(files=("config/evil.yaml",)),
        notifier=recorder,
    )

    assert result["results"][0]["outcome"] == "rejected"
    doc = git(
        root, "show", f"{result['branch']}:docs/self-build/SHIFT-{result['date']}.md"
    ).stdout
    assert "quarantined SB-T1" in doc
    queue = self_build.needs_owner_mod.queue_path(cfg)
    queued = queue.read_text(encoding="utf-8")
    assert "Self-build item SB-T1 tripped the rails" in queued
    assert '"notified": true' in queued
    assert len([message for message in recorder.messages if "Rail tripped" in message]) == 1
    before = len(recorder.messages)
    pending = self_build.needs_owner_mod.notify_pending(cfg, notifier=recorder)
    assert pending["sent"] == 0
    assert len(recorder.messages) == before


def test_a_local_proposer_skips_the_cloud_quota_wait(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    cfg["offload"]["providers"].append(
        {
            "name": "local",
            "mode": "batch",
            "command": [sys.executable, "-c", "print('local')", "{prompt}"],
            "read_only": True,
            "family": "local",
            "counts_against_cap": False,
        }
    )
    cfg["self_build"]["proposers"] = ["local"]
    cfg["self_build"]["reviewers"] = ["reviewer"]
    shift = self_build.Shift(
        root=root,
        branch="self-build/night-2026-11-21",
        date="2026-11-21",
        settings=self_build.settings(cfg),
        budget=self_build.rails.Budget(),
        limits=self_build.rails.Limits(),
        cfg=cfg,
        night_log=tmp_path / "NIGHT.md",
        journal=tmp_path / "journal.jsonl",
    )
    self_build.start_night_log(shift, [item()])
    monkeypatch.setattr(
        self_build.offload_mod, "usage", lambda cfg: {"runs": 20, "daily_cap": 20}
    )

    assert self_build.wait_for_quota(shift) == 0.0

    text = shift.night_log.read_text(encoding="utf-8")
    assert "continuing on local" in text
    assert "waiting until" not in text
    records = [
        json.loads(line)
        for line in (tmp_path / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert any(row["event"] == "quota_fallback" for row in records)


def test_review_falls_back_when_the_first_reviewer_is_out_of_quota(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    cfg["offload"]["providers"].append(
        {
            "name": "reviewer2",
            "mode": "batch",
            "command": [sys.executable, "-c", "print('unused')", "{prompt}"],
            "read_only": True,
            "family": "second",
        }
    )
    cfg["self_build"]["reviewers"] = ["reviewer", "reviewer2"]

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            if provider == "reviewer":
                return {
                    "ok": False,
                    "ran": False,
                    "stdout": "",
                    "reason": "daily_cap_reached: 20 of 20 runs used today",
                }
            return {
                "ok": True,
                "ran": True,
                "stdout": "NOTES: the second reviewer read it\nVERDICT: APPROVE",
                "reason": "completed",
            }
        return {
            "ok": True,
            "ran": True,
            "stdout": "```diff\n" + GOOD_DIFF + "```\nNOTES: proposer note",
            "reason": "completed",
        }

    result = run(root, cfg, agent=agent, item_spec=item())

    assert result["landed"] == 1
    doc = git(
        root, "show", f"{result['branch']}:docs/self-build/SHIFT-{result['date']}.md"
    ).stdout
    assert "reviewer (reviewer2)" in doc
    assert "the second reviewer read it" in doc
    assert "review_unavailable" not in doc


def test_notes_are_one_bounded_line():
    text = "done\nNOTES: first note\nNOTES: second note"
    assert self_build.extract_notes(text) == "first note second note"
    assert self_build.extract_notes("no note here") == ""
    assert len(self_build.extract_notes("NOTES: " + "x" * 2000)) == 800


def test_quota_reset_math_is_the_utc_day_not_local_midnight():
    late = datetime(2026, 11, 21, 23, 0, tzinfo=UTC)
    assert self_build.seconds_to_quota_reset(late) == 3660.0


def test_no_commit_shift_plans_without_touching_git(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    head_before = git(root, "rev-parse", "HEAD").stdout
    branches_before = git(root, "for-each-ref", "--format=%(refname)", "refs/heads").stdout
    status_before = git(root, "status", "--porcelain").stdout

    result = self_build.run_shift(
        cfg, root=root, items=[item()], no_commit=True, do_preflight=False
    )

    assert result["ok"] is True
    assert result["mode"] == "no_commit"
    assert "branch" not in result
    assert "journal" not in result
    assert "results" not in result
    assert result["plans"] == [
        {"id": "SB-T1", "title": "Add a new test file", "files": ["tests/new_test.py"]}
    ]
    plan = Path(result["plan_path"]).read_text(encoding="utf-8")
    assert "SB-T1" in plan
    assert "The smallest change that proves the machine." in plan
    assert not (root / ".worktrees").exists()
    assert git(root, "rev-parse", "HEAD").stdout == head_before
    assert git(root, "for-each-ref", "--format=%(refname)", "refs/heads").stdout == branches_before
    assert git(root, "status", "--porcelain").stdout == status_before


def test_dry_run_writes_nothing(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = self_build.run_shift(cfg, root=root, dry_run=True, do_preflight=False)

    assert result["dry_run"] is True
    assert result["selected"] != [] or result["backlog"]["candidates"] == 0
    assert "branch" not in result
    assert "journal" not in result
    assert not (root / ".worktrees").exists()
    assert not (tmp_path / "data" / "logs" / "self_build.jsonl").exists()


def test_a_hot_gpu_stops_before_the_first_item(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    calls: list[str] = []
    baseline = git(root, "rev-parse", "HEAD").stdout.strip()

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        calls.append(prompt)
        return {"ok": True, "ran": True, "stdout": "no diff", "reason": "completed"}

    monkeypatch.setattr(
        self_build.sensors,
        "gpu_temp_c",
        lambda: self_build.sensors.Reading("gpu_temp_c", 90.0, "C", "test"),
    )
    monkeypatch.setattr(
        self_build.sensors,
        "disk_used_pct",
        lambda path: self_build.sensors.Reading("disk_used_pct", 40.0, "%", "test"),
    )

    result = self_build.run_shift(
        cfg,
        root=root,
        items=[item()],
        do_preflight=False,
        agent=agent,
        notifier=Recorder(),
        acceptance_defaults=[],
    )

    assert calls == []
    assert result["results"] == []
    assert "gpu" in result["stopped"]
    assert git(root, "rev-parse", "HEAD").stdout.strip() == baseline


def test_the_diff_and_verdict_parsers_are_strict():
    assert "b/tests/new_test.py" in self_build.extract_diff(f"prose\n```diff\n{GOOD_DIFF}```\n")
    assert self_build.extract_diff("no block here") == ""

    assert self_build.parse_verdict("ok\nVERDICT: APPROVE")[0] is True
    approved, reason = self_build.parse_verdict("VERDICT: REJECT scope creep")
    assert approved is False
    assert "scope creep" in reason
    assert self_build.parse_verdict("looks fine")[0] is False


def test_a_seed_plan_is_read_from_frontmatter(tmp_path):
    root = make_repo(tmp_path)
    directory = root / "docs" / "self-build" / "backlog"
    directory.mkdir(parents=True)
    (directory / "SB-900.md").write_text(
        "---\n"
        'id: "SB-900"\n'
        'title: "Add a test"\n'
        "class: build\n"
        "score: 4\n"
        "files: [tests/new_test.py]\n"
        "acceptance:\n"
        '  - ["python", "-m", "pytest", "-q", "tests/new_test.py"]\n'
        "---\n\n## Problem\n\nSomething measured.\n",
        encoding="utf-8",
    )

    seeds = self_build.load_seeds(root)

    assert seeds[0]["id"] == "SB-900"
    assert seeds[0]["acceptance"][0][0] == "python"
    assert "Problem" in seeds[0]["plan"]


def test_a_generated_test_already_on_the_base_branch_is_not_selected_again():
    candidate = {
        "id": "GAP-TESTS-config",
        "title": "Add a dedicated test file for faraday_ops/config.py",
        "class": "build",
        "score": 4,
        "files": ["tests/test_config.py"],
        "acceptance": [["python", "-m", "pytest", "-q", "tests/test_config.py"]],
        "why": "covered",
        "evidence": "tests/test_config.py is absent",
    }
    payload = {"candidates": [candidate]}

    assert self_build.select_items(payload, [], limit=1) != []
    assert (
        self_build.select_items(
            payload, [], limit=1, existing={"tests/test_config.py"}
        )
        == []
    )
    seed = {**candidate, "id": "SB-900", "new_files": ["tests/test_config.py"]}
    assert (
        self_build.select_items({}, [seed], limit=1, existing={"tests/test_config.py"})
        == []
    )


def test_the_self_build_baseline_includes_head_staged_and_uncommitted_files(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)
    (root / "tests" / "test_config.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    git(root, "add", "-A")
    git(root, "commit", "-m", "base test")
    (root / "tests" / "test_geometry.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (root / "tests" / "test_needs_owner.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    git(root, "add", "tests/test_needs_owner.py")

    directory = root / "docs" / "self-build" / "backlog"
    directory.mkdir(parents=True)
    for item_id, path in (
        ("SB-900", "tests/test_config.py"),
        ("SB-901", "tests/test_geometry.py"),
        ("SB-902", "tests/test_needs_owner.py"),
    ):
        (directory / f"{item_id}.md").write_text(
            "---\n"
            f'id: "{item_id}"\n'
            f'title: "Add {path}"\n'
            "class: build\n"
            "score: 4\n"
            f"files: [{path}]\n"
            f"new_files: [{path}]\n"
            "acceptance:\n"
            f'  - ["python", "-m", "pytest", "-q", "{path}"]\n'
            "---\n\n## Problem\n\nAlready present.\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(
        self_build.gaps_mod,
        "scan",
        lambda *args, **kwargs: {"candidates": [], "counts": {"candidates": 0}},
    )

    result = self_build.run_shift(cfg, root=root, dry_run=True, do_preflight=False)

    assert result["selected"] == []


def test_an_oversized_proposal_is_retried_instead_of_quarantined(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path, attempts=2)
    lines = 401
    oversized = (
        "diff --git a/tests/new_test.py b/tests/new_test.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/tests/new_test.py\n"
        f"@@ -0,0 +1,{lines} @@\n"
        + "\n".join(f"+line {number}" for number in range(lines))
        + "\n"
    )
    proposals = 0

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        nonlocal proposals
        if "You are the independent reviewer" in prompt:
            return {"ok": True, "ran": True, "stdout": "VERDICT: APPROVE", "reason": "completed"}
        proposals += 1
        diff = oversized if proposals == 1 else GOOD_DIFF
        return {"ok": True, "ran": True, "stdout": f"```diff\n{diff}```", "reason": "completed"}

    result = run(root, cfg, agent=agent, item_spec=item())

    assert result["landed"] == 1, result
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"event": "size_retry"' in journal


def test_an_unused_call_binding_keeps_the_call(tmp_path):
    root = make_repo(tmp_path)
    cfg = file_cfg(root, tmp_path)
    content = (
        "def helper():\n"
        "    return 1\n"
        "\n"
        "def test_ok():\n"
        "    value = helper()\n"
    )

    def agent(provider: str, prompt: str, cwd: Path, cancel) -> dict:
        if "You are the independent reviewer" in prompt:
            return {"ok": True, "ran": True, "stdout": "VERDICT: APPROVE", "reason": "completed"}
        return {
            "ok": True,
            "ran": True,
            "stdout": f"```file path=tests/new_test.py\n{content}```\nNOTES: unused binding",
            "reason": "completed",
        }

    result = run(
        root,
        cfg,
        agent=agent,
        item_spec=item(
            acceptance=[
                [sys.executable, "-m", "ruff", "check", "tests/new_test.py"],
                [sys.executable, "-m", "pytest", "-q", "tests/new_test.py"],
            ]
        ),
    )

    assert result["landed"] == 1, result
    fixed = git(root, "show", f"{result['branch']}:tests/new_test.py").stdout
    assert "helper()" in fixed
    assert "value = helper()" not in fixed


def test_git_children_do_not_inherit_service_secrets(monkeypatch):
    monkeypatch.setenv("FARADAY_TELEGRAM_TOKEN", "secret")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Faraday Test")

    env = self_build._git_env()

    assert "FARADAY_TELEGRAM_TOKEN" not in env
    assert env["GIT_AUTHOR_NAME"] == "Faraday Test"


def test_default_provider_fallbacks_include_the_local_models():
    defaults = self_build.settings({})

    assert "faraday-moe" in defaults["proposers"]
    assert "faraday-gemma" in defaults["reviewers"]
    assert "faraday-moe" in defaults["reviewers"]


def test_telegram_credentials_are_read_by_name_only(tmp_path):
    env = tmp_path / "faraday.env"
    env.write_text(
        "FARADAY_TELEGRAM_TOKEN=t0ken\n"
        "UNRELATED_SECRET=do-not-read\n"
        "FARADAY_TELEGRAM_CHAT_ID=42\n",
        encoding="utf-8",
    )

    values = self_build.delivery_credentials(env)

    assert values == {"FARADAY_TELEGRAM_TOKEN": "t0ken", "FARADAY_TELEGRAM_CHAT_ID": "42"}


@pytest.fixture(autouse=True)
def _passthrough_sandbox_without_bwrap(monkeypatch):
    """Hosts without bwrap (CI) run the ordinary shift tests unsandboxed.

    The sandbox itself is covered in test_self_build_sandbox.py.
    """
    if not workbench_sandbox.available():
        monkeypatch.setattr(
            self_build, "sandbox_argv", lambda argv, worktree, env, **_: list(argv)
        )


CONFTEST_DIFF = """diff --git a/tests/conftest.py b/tests/conftest.py
new file mode 100644
--- /dev/null
+++ b/tests/conftest.py
@@ -0,0 +1 @@
+X = 1
"""


def test_a_diff_outside_the_items_files_is_not_applied(tmp_path):
    root = make_repo(tmp_path)
    cfg = make_cfg(root, tmp_path)

    result = run(root, cfg, agent=agent_for(CONFTEST_DIFF), item_spec=item())

    assert result["landed"] == 0
    journal = (tmp_path / "data" / "logs" / "self_build.jsonl").read_text(encoding="utf-8")
    assert '"event": "proposal_outside_files"' in journal
    assert "tests/conftest.py" in journal
    assert not (root / "tests" / "conftest.py").exists()
    branch = result["branch"]
    assert git(root, "show", f"{branch}:tests/conftest.py").returncode != 0


def test_diff_paths_names_rename_targets():
    diff = "diff --git a/a.py b/b.py\nrename from a.py\nrename to b.py\n"
    assert self_build.paths_outside(diff, ["a.py"]) == ["b.py"]
