"""A sprint is leased, allowlisted and bounded, and always leaves one outcome."""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import pytest

from faraday_ops import (
    budget,
    cli,
    config,
    eye_publish,
    goals,
    initiative,
    needs_owner,
    sprint,
    state,
    work_queue,
)

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
COOL = budget.GpuSample(util_pct=85, temp_c=55, measured=True)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    return tmp_path


def cfg(tmp_path, *, enabled: bool = True):
    base = config.load()
    node = base.setdefault("daemon", {})
    node["sprints_enabled"] = enabled
    node["lease_file"] = str(tmp_path / "gpu.lease")
    return base


def eligible_job():
    # Hygiene, so eligibility does not depend on the owner's goals file existing.
    return {"id": "goal:test", "title": "a bounded task", "kind": "goal_gap", "hygiene": "test"}


# --------------------------------------------------------------------------
# The allowlist
# --------------------------------------------------------------------------
def test_repo_code_is_writable(tmp_path):
    okay, why = sprint.may_write(cfg(tmp_path), "faraday_ops/daemon.py")
    assert okay is True, why


def test_tier_four_is_refused_even_if_the_config_allows_it(tmp_path):
    base = cfg(tmp_path)
    base["daemon"]["sprint"]["writable"].append("config/")
    for path in ("SOUL.md", "config/config.yaml", "bootstrap.sh", "deploy/systemd/faraday-daemon.service"):
        okay, why = sprint.may_write(base, path)
        assert okay is False, path
        assert "Tier 4" in why


def test_an_absolute_or_escaping_path_is_refused(tmp_path):
    base = cfg(tmp_path)
    assert sprint.may_write(base, "/etc/passwd")[0] is False
    assert sprint.may_write(base, "../../etc/passwd")[0] is False


def test_a_path_outside_the_allowlist_is_refused(tmp_path):
    okay, why = sprint.may_write(cfg(tmp_path), "README.md")
    assert okay is False
    assert "outside daemon.sprint.writable" in why


# --------------------------------------------------------------------------
# The lease
# --------------------------------------------------------------------------
def test_the_lease_is_exclusive_and_expires(tmp_path):
    path = tmp_path / "gpu.lease"
    first = sprint.acquire(path, "sprint:1", now=MOMENT, ttl_s=60)
    assert first["ok"] is True
    second = sprint.acquire(path, "sprint:2", now=MOMENT, ttl_s=60)
    assert second["ok"] is False
    assert "held by sprint:1" in second["reason"]
    later = sprint.acquire(path, "sprint:2", now=MOMENT + timedelta(seconds=120), ttl_s=60)
    assert later["ok"] is True
    assert sprint.release(path, "sprint:1") is False
    assert sprint.release(path, "sprint:2") is True


def test_an_interactive_session_always_wins(tmp_path):
    path = tmp_path / "gpu.lease"
    sprint.acquire(path, "sprint:1", now=MOMENT, ttl_s=600)
    taken = sprint.acquire(path, sprint.INTERACTIVE, now=MOMENT, ttl_s=60, interactive=True)
    assert taken["ok"] is True and taken["preempted"] is True
    assert sprint.acquire(path, "sprint:2", now=MOMENT, ttl_s=60)["ok"] is False


def test_a_sprint_cannot_steal_from_a_live_interactive_lease(tmp_path):
    path = tmp_path / "gpu.lease"
    sprint.acquire(path, sprint.INTERACTIVE, now=MOMENT, ttl_s=60, interactive=True)
    assert sprint.lease_held_by_interactive(path, now=MOMENT) is True
    assert sprint.acquire(path, "sprint:1", now=MOMENT)["ok"] is False


# --------------------------------------------------------------------------
# Presence
# --------------------------------------------------------------------------
def test_no_graphical_session_fails_closed_unless_headless_is_declared(tmp_path, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    monkeypatch.setattr(budget, "compute_usage", lambda: ({}, ""))
    # A daemon has no DISPLAY even when the owner is at the desk, so a missing
    # variable is not evidence that nobody is there.
    result = sprint.presence(cfg(tmp_path))
    assert result["busy"] is True
    assert "assume_headless" in result["reason"]

    declared = cfg(tmp_path)
    declared["daemon"]["assume_headless"] = True
    allowed = sprint.presence(declared)
    assert allowed["busy"] is False
    assert "headless" in allowed["reason"]


def test_unknown_presence_is_busy(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sprint, "_idle_ms", lambda: (None, "xprintidle not installed"))
    result = sprint.presence(cfg(tmp_path))
    assert result["busy"] is True
    assert "unmeasured" in result["reason"]


def test_an_active_desk_is_busy(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sprint, "_idle_ms", lambda: (5_000, ""))
    assert sprint.presence(cfg(tmp_path))["busy"] is True


def test_a_foreign_gpu_process_is_busy(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sprint, "_idle_ms", lambda: (600_000, ""))
    monkeypatch.setattr(budget, "compute_usage", lambda: ({4242: 4096}, ""))
    result = sprint.presence(cfg(tmp_path))
    assert result["busy"] is True
    assert "4242" in result["reason"]


def test_a_tiny_foreign_gpu_context_is_not_active_work(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sprint, "_idle_ms", lambda: (600_000, ""))
    monkeypatch.setattr(budget, "compute_usage", lambda: ({4242: 56}, ""))

    result = sprint.presence(cfg(tmp_path))

    assert result["busy"] is False
    ignored = [check for check in result["checks"] if check["check"] == "gpu pids ignored"]
    assert ignored and "4242:56 MB" in ignored[0]["detail"]


def test_an_unknown_foreign_gpu_allocation_still_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sprint, "_idle_ms", lambda: (600_000, ""))
    monkeypatch.setattr(budget, "compute_usage", lambda: ({4242: None}, ""))

    assert sprint.presence(cfg(tmp_path))["busy"] is True


def test_an_idle_desk_with_no_foreign_gpu_is_free(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sprint, "_idle_ms", lambda: (600_000, ""))
    monkeypatch.setattr(budget, "compute_usage", lambda: ({}, ""))
    assert sprint.presence(cfg(tmp_path))["busy"] is False


# --------------------------------------------------------------------------
# The prompt
# --------------------------------------------------------------------------
def test_the_prompt_never_carries_goal_notes(tmp_path):
    parsed = goals.parse(
        "## Company — margin\n- metric: skus_below_margin_floor\n- target: 0\n"
        "- source: margins\n- note: a private family number\n",
        path=tmp_path / "g.md",
    )
    note = parsed.goals[0].notes[0]
    job = {"title": "t", "goal": parsed.goals[0].id, "detail": "the metric is 2"}
    prompt = sprint.prompt_for(job)
    assert note not in prompt
    assert parsed.goals[0].id in prompt


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------
def test_sprints_are_off_until_the_owner_arms_them(tmp_path):
    result = sprint.run_sprint(cfg(tmp_path, enabled=False), eligible_job(), now=MOMENT)
    assert result["outcome"] == "blocked"
    assert "sprints_enabled is false" in result["reason"]


def test_an_ineligible_job_never_runs(tmp_path):
    result = sprint.run_sprint(cfg(tmp_path), {"id": "x", "title": "no goal"}, now=MOMENT)
    assert result["outcome"] == "blocked"
    assert "not eligible" in result["reason"]


def test_a_busy_desk_blocks_the_sprint(tmp_path):
    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        presence_check=lambda **kwargs: {"busy": True, "reason": "desk in use"},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
    )
    assert result["outcome"] == "blocked"
    assert "desk busy" in result["reason"]


def test_an_unmeasured_card_blocks_the_sprint(tmp_path):
    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=budget.GpuSample(measured=False, detail="no driver"),
        unload=lambda *a, **k: {"ok": True},
    )
    assert result["outcome"] == "blocked"
    assert "unmeasured" in result["reason"]


def test_sprint_candidates_include_goal_jobs_from_the_owners_file(tmp_path, monkeypatch):
    path = tmp_path / "goals.md"
    path.write_text(
        "## Company — release\n- metric: release_items_open\n- target: 0\n"
        "- source: release\n- weight: 4\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(path))
    job = {
        "id": "goal:company-release", "title": "close the release gap", "kind": "goal_gap",
        "class": work_queue.PREPARE, "goal": "company-release", "hygiene": "",
        "value": 4.0, "age_hours": 0, "score": 4.0, "tier": 2, "needs_model": True,
    }
    monkeypatch.setattr(
        work_queue,
        "candidates",
        lambda *args, **kwargs: [dict(job)] if kwargs.get("goals_file") else [],
    )

    plan = sprint.candidate_jobs(cfg(tmp_path))

    assert plan["top"]["id"] == "goal:company-release"
    assert plan["top"]["goal_weight"] == 4.0


def test_a_sprint_records_its_own_measured_job_cost(tmp_path):
    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=lambda cfg, job, ctx: {"outcome": "needs_owner", "detail": "a draft"},
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        record_sample=lambda cfg, **kwargs: {"minutes": 2.5},
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "autonomy.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )

    assert result["outcome"] == "needs_owner"
    assert budget.job_costs(cfg(tmp_path))["goal:test"] == 2.5


def test_the_budget_gate_refuses_when_the_measured_minutes_are_spent(tmp_path):
    base = cfg(tmp_path)
    # Build the day's counter through the measured-sample path, not by writing
    # the minutes field directly: the gate must read what sampling recorded.
    budget.record_sample(base, sample=COOL, seconds=budget.daily_cap(base) * 60.0)

    result = sprint.run_sprint(
        base,
        eligible_job(),
        now=MOMENT,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "autonomy.jsonl",
        run_path_override=tmp_path / "run.json",
    )

    assert result["outcome"] == "blocked"
    assert "already spent today" in result["reason"]
    line = json.loads((tmp_path / "autonomy.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert line["outcome"] == "blocked"
    assert "already spent today" in line["reason"]


def test_one_outcome_and_a_journal_line(tmp_path):
    journal = tmp_path / "autonomy.jsonl"
    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=lambda cfg, job, ctx: {"outcome": "needs_owner", "detail": "a draft", "reason": ""},
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=journal,
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )
    assert result["outcome"] == "needs_owner"
    assert result["ok"] is True
    line = json.loads(journal.read_text(encoding="utf-8").splitlines()[-1])
    assert line["outcome"] == "needs_owner"
    assert line["sprint"] == result["run_id"]
    projection = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert projection["status"] == "needs_owner"
    # The lease is released on the way out.
    assert (tmp_path / "gpu.lease").exists() is False


def test_an_abort_writes_a_checkpoint(tmp_path):
    def explode(cfg, job, ctx):
        ctx.step("about to spend")
        raise sprint.SprintAborted("wall clock exceeded", kind="aborted")

    checkpoint = tmp_path / "checkpoint.json"
    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=explode,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=checkpoint,
    )
    assert result["outcome"] == "blocked"
    assert "wall clock" in result["reason"]
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert saved["outcome"] == "aborted"
    assert saved["job"]["id"] == "goal:test"


def test_the_transient_unit_carries_the_guards(tmp_path):
    command = sprint.transient_command(cfg(tmp_path), ["python", "-m", "faraday_ops"], unit="faraday-sprint-1")
    joined = " ".join(command)
    assert "--user" in joined
    assert "--wait" in command
    assert "--pipe" in command
    assert "KillMode=control-group" in joined
    assert "MemoryMax=" in joined
    assert "unit=faraday-sprint-1" in joined
    assert "--working-directory=" in joined


def test_the_transient_unit_carries_the_graphical_session(tmp_path):
    command = sprint.transient_command(
        cfg(tmp_path),
        ["python", "-m", "faraday_ops"],
        unit="faraday-sprint-1",
        env={"DISPLAY": ":1", "FARADAY_DATA_DIR": "/tmp/data"},
    )
    assert "--setenv=DISPLAY=:1" in command
    assert "--setenv=FARADAY_DATA_DIR=/tmp/data" in command


# --------------------------------------------------------------------------
# The run is supervised, heartbeats and samples while the model works
# --------------------------------------------------------------------------
def test_the_heartbeat_moves_and_gpu_is_sampled_while_the_model_works(tmp_path):
    beats: list[str] = []
    samples: list[budget.GpuSample] = []
    credits: list[float] = []

    def record(cfg, *, sample=None, seconds=None, **kwargs):
        samples.append(sample)
        credits.append(seconds)
        return {"minutes": 2.0}

    def dispatch(cfg, job, ctx):
        deadline = time.time() + 0.5
        while time.time() < deadline:
            try:
                run = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                run = {}
            if run.get("heartbeat_at"):
                beats.append(run["heartbeat_at"])
            time.sleep(0.02)
        return {"outcome": "needs_owner", "detail": "a draft"}

    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=dispatch,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        monitor=True,
        sample_seconds=0.02,
        sampler=lambda: COOL,
        record_sample=record,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )

    assert result["outcome"] == "needs_owner"
    assert len(set(beats)) >= 2, beats
    assert len(samples) >= 3, samples
    assert all(item.util_pct == 85 for item in samples)
    assert credits and all(credit == 0.02 for credit in credits[:-1]), credits
    assert result["budget"]["gpu_minutes"] == 2.0


def test_a_supervised_sprint_runs_in_a_transient_unit_and_reads_its_result(tmp_path):
    seen: dict = {}

    def launcher(command, timeout_s, result_path):
        seen["command"] = command
        seen["timeout_s"] = timeout_s
        result_path.write_text(
            json.dumps({"ok": True, "outcome": "needs_owner", "run_id": "supervised"}),
            encoding="utf-8",
        )
        return {"ok": True, "returncode": 0, "stdout": "", "stderr": ""}

    result = sprint.run_supervised(
        cfg(tmp_path),
        eligible_job(),
        launcher=launcher,
        now=MOMENT,
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
    )

    assert result["run_id"] == "supervised"
    joined = " ".join(seen["command"])
    assert "--wait" in seen["command"] and "--pipe" in seen["command"]
    assert "sprint --job-file" in joined and "--result" in joined
    assert seen["timeout_s"] > sprint.DEFAULT_WALL_MINUTES * 60


def test_a_sprint_stops_when_an_interactive_session_takes_the_lease(tmp_path):
    checkpoint = tmp_path / "checkpoint.json"

    def dispatch(cfg, job, ctx):
        sprint.acquire(ctx.lease_path, sprint.INTERACTIVE, ttl_s=60, interactive=True)
        ctx.step("the next step")
        return {"outcome": "needs_owner"}

    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=dispatch,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=checkpoint,
    )

    assert result["outcome"] == "blocked"
    assert "gpu lease moved to interactive" in result["reason"]
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert saved["outcome"] == "preempted"


def test_the_monitor_renews_the_lease_while_the_run_is_alive(tmp_path):
    seen: dict[str, str] = {}

    def dispatch(cfg, job, ctx):
        seen["first"] = json.loads(ctx.lease_path.read_text(encoding="utf-8"))["expires"]
        time.sleep(0.4)
        seen["last"] = json.loads(ctx.lease_path.read_text(encoding="utf-8"))["expires"]
        return {"outcome": "needs_owner", "detail": "still ours"}

    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=dispatch,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        monitor=True,
        sample_seconds=0.05,
        sampler=lambda: COOL,
        record_sample=lambda cfg, **kwargs: {"minutes": 0.0},
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )

    assert result["outcome"] == "needs_owner"
    assert seen["last"] > seen["first"]


def test_a_unit_that_exits_without_a_result_is_blocked_and_journalled(tmp_path):
    journal = tmp_path / "a.jsonl"
    result = sprint.run_supervised(
        cfg(tmp_path),
        eligible_job(),
        launcher=lambda command, timeout_s, result_path: {
            "ok": True,
            "returncode": 0,
            "stdout": "",
            "stderr": "",
        },
        now=MOMENT,
        journal_path_override=journal,
        run_path_override=tmp_path / "run.json",
    )

    assert result["outcome"] == "blocked"
    assert "without a readable result" in result["reason"]
    line = json.loads(journal.read_text(encoding="utf-8").splitlines()[-1])
    assert line["outcome"] == "blocked"
    assert line["sprint"] == result["run_id"]


def test_a_missing_systemd_run_refuses_instead_of_running_in_process(tmp_path, monkeypatch):
    monkeypatch.setattr(sprint.shutil, "which", lambda name: None)
    result = sprint.run_supervised(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
    )

    assert result["outcome"] == "blocked"
    assert "systemd-run is not installed" in result["reason"]


def test_the_explicit_in_process_switch_still_runs(tmp_path):
    base = cfg(tmp_path)
    base["daemon"]["use_systemd_run"] = False
    result = sprint.run_supervised(
        base,
        eligible_job(),
        now=MOMENT,
        dispatch=lambda cfg, job, ctx: {"outcome": "needs_owner", "detail": "in process"},
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )

    assert result["outcome"] == "needs_owner"


def test_the_child_entry_writes_the_outcome_it_was_asked_for(tmp_path):
    job_file = tmp_path / "job.json"
    result_file = tmp_path / "result.json"
    job_file.write_text(json.dumps({"id": "x", "title": "no goal"}), encoding="utf-8")

    code = cli.main(
        [
            "sprint",
            "--job-file",
            str(job_file),
            "--result",
            str(result_file),
        ]
    )

    assert code == 1
    saved = json.loads(result_file.read_text(encoding="utf-8"))
    assert saved["outcome"] == "blocked"
    assert "not eligible" in saved["reason"]


def test_budget_limits_stop_a_step(tmp_path):
    ctx = sprint.SprintContext(
        cfg=cfg(tmp_path),
        run_id="r",
        budget=sprint.SprintBudget(max_tool_calls=1),
    )
    ctx.step("one", tool_call=True)
    with pytest.raises(sprint.SprintAborted):
        ctx.step("two", tool_call=True)


# --------------------------------------------------------------------------
# The daemon's face on the eye
# --------------------------------------------------------------------------
def _eye_moods(monkeypatch, tmp_path, dispatch, *, sample=COOL, busy=False):
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(eye_publish, "report", lambda source, mood: seen.append((source, mood)))
    monkeypatch.setattr(
        state, "publish", lambda *a, **k: pytest.fail("the daemon must not publish directly")
    )
    sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=dispatch,
        presence_check=lambda **kwargs: {"busy": busy, "reason": "desk in use" if busy else ""},
        sample=sample,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )
    assert {source for source, _ in seen} <= {"daemon"}
    return [mood for _, mood in seen]


def test_a_sprint_is_working_then_pleased_when_it_succeeds(tmp_path, monkeypatch):
    done = lambda cfg, job, ctx: {"outcome": "needs_owner", "detail": "a draft", "reason": ""}  # noqa: E731
    assert _eye_moods(monkeypatch, tmp_path, done) == ["working", "pleased"]


def test_a_sprint_that_fails_is_concerned(tmp_path, monkeypatch):
    failed = lambda cfg, job, ctx: {"outcome": "blocked", "reason": "the tests failed"}  # noqa: E731
    assert _eye_moods(monkeypatch, tmp_path, failed) == ["working", "concerned"]

    def crash(cfg, job, ctx):
        raise RuntimeError("runner fell over")

    assert _eye_moods(monkeypatch, tmp_path, crash) == ["working", "concerned"]


def test_a_sprint_stopped_by_its_budget_is_an_alert(tmp_path, monkeypatch):
    def overrun(cfg, job, ctx):
        raise sprint.SprintAborted("wall clock 41 min exceeded 40 min", kind="aborted")

    assert _eye_moods(monkeypatch, tmp_path, overrun) == ["working", "alert"]


def test_a_sprint_the_owner_stopped_goes_back_to_idle(tmp_path, monkeypatch):
    def taken(cfg, job, ctx):
        raise sprint.SprintAborted("the gpu lease moved to tui; interactive always wins", kind="preempted")

    assert _eye_moods(monkeypatch, tmp_path, taken) == ["working", "idle"]


def test_a_hot_card_is_an_alert_and_a_busy_desk_is_silent(tmp_path, monkeypatch):
    never = lambda cfg, job, ctx: pytest.fail("must not dispatch")  # noqa: E731
    hot = budget.GpuSample(util_pct=10, temp_c=90, measured=True)
    assert _eye_moods(monkeypatch, tmp_path, never, sample=hot) == ["alert"]
    assert _eye_moods(monkeypatch, tmp_path, never, busy=True) == []


# --------------------------------------------------------------------------
# Deep planning when the action list is empty
# --------------------------------------------------------------------------
def goals_with_one_objective(tmp_path, monkeypatch, *, note: str = ""):
    path = tmp_path / "goals.md"
    body = (
        "## Company — one new model listed each month\n"
        "- metric: listings_published_this_month\n"
        "- target: 1\n"
        "- source: catalogue\n"
        "- weight: 2\n"
    )
    if note:
        body += f"- note: {note}\n"
    path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(path))
    return goals.load(cfg(tmp_path))


def test_a_planning_round_is_not_offered_while_work_exists(tmp_path, monkeypatch):
    goals_with_one_objective(tmp_path, monkeypatch)
    job = {
        "id": "order:7",
        "title": "a stale order",
        "kind": "stale_order",
        "class": work_queue.PREPARE,
        "hygiene": "an open order blocks revenue",
        "value": 8.0,
        "age_hours": 30,
        "score": 18.0,
        "tier": 2,
        "needs_model": False,
    }
    monkeypatch.setattr(work_queue, "candidates", lambda *args, **kwargs: [dict(job)])

    plan = sprint.candidate_jobs(cfg(tmp_path))

    assert plan["planning"] is False
    assert plan["top"] is None


def test_a_needs_owner_sprint_is_put_in_the_owner_queue(tmp_path):
    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=lambda cfg, job, ctx: {
            "outcome": "needs_owner",
            "detail": "a concrete draft",
            "reason": "",
        },
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "autonomy.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )

    assert result["owner_item"]
    items = needs_owner.open_items(cfg(tmp_path))
    assert len(items) == 1
    assert items[0]["kind"] == "sprint_proposal"
    assert items[0]["source"] == "goal:test"
    assert "a concrete draft" in items[0]["detail"]


def test_the_planning_prompt_has_objectives_but_not_notes(tmp_path, monkeypatch):
    parsed = goals_with_one_objective(tmp_path, monkeypatch, note="a private family number")
    initiative.record(
        cfg(tmp_path),
        kind="research",
        goal=parsed.goals[0].id,
        title="Read the public print guide",
        detail="never copy Customer Jane Doe into a prompt",
    )
    job = {"kind": "planning_round", "goal": parsed.goals[0].id, "title": "plan"}

    prompt = sprint.prompt_for(job, cfg(tmp_path))

    assert "Deep thinking round" in prompt
    assert parsed.goals[0].id in prompt
    assert parsed.goals[0].metric in prompt
    assert "a private family number" not in prompt
    assert "Read the public print guide" in prompt
    assert "Customer Jane Doe" not in prompt
    assert '"kind":"research"' in prompt


def test_planning_is_not_offered_without_a_goals_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(tmp_path / "missing.md"))
    monkeypatch.setattr(work_queue, "candidates", lambda *args, **kwargs: [])

    plan = sprint.candidate_jobs(cfg(tmp_path))

    assert plan["planning"] is False
    assert plan["top"] is None


def test_a_planning_round_uses_its_own_cooldown(tmp_path, monkeypatch):
    job = {
        "id": "plan:next",
        "kind": "planning_round",
        "class": work_queue.PREPARE,
        "goal": "company-release",
        "hygiene": "",
        "title": "plan",
        "needs_model": True,
    }
    monkeypatch.setattr(
        sprint,
        "candidate_jobs",
        lambda *args, **kwargs: {"ok": True, "top": job, "planning": True},
    )
    state = {"last_sprint_at": (MOMENT - timedelta(minutes=5)).isoformat()}

    result = sprint.maybe_run(cfg(tmp_path), state, now=MOMENT)

    assert result["ran"] is False
    assert result["reason"] == "planning cooldown"


def test_the_planning_prompt_does_not_copy_journal_detail(tmp_path, monkeypatch):
    parsed = goals_with_one_objective(tmp_path, monkeypatch)
    journal = work_queue.journal_path(cfg(tmp_path))
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(
        json.dumps(
            {
                "at": MOMENT.isoformat(),
                "job": "order:7",
                "action": "queued_for_owner",
                "detail": "Order #7 for Customer Jane Doe",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    job = {"kind": "planning_round", "goal": parsed.goals[0].id, "title": "plan"}

    prompt = sprint.prompt_for(job, cfg(tmp_path))

    assert "order:7" in prompt
    assert "Customer Jane Doe" not in prompt


def test_the_planner_dispatch_records_actions_without_an_owner_summary(tmp_path, monkeypatch):
    parsed = goals_with_one_objective(tmp_path, monkeypatch)
    loaded = cfg(tmp_path)
    raw = json.dumps(
        [
            {
                "kind": "research",
                "goal": parsed.goals[0].id,
                "title": "Research the print path",
                "subject": "PLA print settings",
            }
        ]
    )
    # Imported inside sprint._dispatch_planner; patch the module the import sees.
    from faraday_ops import runner

    monkeypatch.setattr(
        runner,
        "run_agent",
        lambda *args, **kwargs: {"ok": True, "text": raw, "tokens_total": 12},
    )
    job = {
        "id": "plan:next",
        "kind": "planning_round",
        "goal": parsed.goals[0].id,
        "agent": "architect",
        "task": "design_review",
        "title": "plan",
    }
    ctx = sprint.SprintContext(cfg=loaded, run_id="r", budget=sprint.SprintBudget())

    result = sprint._dispatch_planner(loaded, job, ctx)

    assert result["outcome"] == "needs_owner"
    assert result["owner_item"] is False
    assert result["tokens"] == 12
    from faraday_ops import initiative

    assert len(initiative.open_actions(loaded)) == 1


def test_the_planner_dispatch_treats_an_empty_plan_as_a_no_op(tmp_path, monkeypatch):
    parsed = goals_with_one_objective(tmp_path, monkeypatch)
    loaded = cfg(tmp_path)
    from faraday_ops import runner

    monkeypatch.setattr(
        runner,
        "run_agent",
        lambda *args, **kwargs: {"ok": True, "text": "[]", "tokens_total": 4},
    )
    job = {
        "id": "plan:next",
        "kind": "planning_round",
        "goal": parsed.goals[0].id,
        "agent": "architect",
        "task": "design_review",
        "title": "plan",
    }
    ctx = sprint.SprintContext(cfg=loaded, run_id="r", budget=sprint.SprintBudget())

    result = sprint._dispatch_planner(loaded, job, ctx)

    assert result["outcome"] == "needs_owner"
    assert result["owner_item"] is False
    assert needs_owner.open_items(loaded) == []
