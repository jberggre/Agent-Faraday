"""The initiative list: plans become durable actions and those actions run."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from faraday_ops import config as config_mod
from faraday_ops import goals, initiative, needs_owner, work_queue, worker
from faraday_ops.graph import Graph

MOMENT = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    monkeypatch.setattr(worker, "thermal_ok", lambda cfg: (True, ""))
    return tmp_path


def goals_file(tmp_path, monkeypatch, *, note: str = ""):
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
    cfg = config_mod.load()
    return cfg, goals.load(cfg)


def plan(*actions):
    return "```json\n" + json.dumps(list(actions)) + "\n```"


def test_a_plan_becomes_a_durable_action_list(tmp_path, monkeypatch):
    cfg, parsed = goals_file(tmp_path, monkeypatch)
    goal_id = parsed.goals[0].id
    raw = plan(
        {
            "kind": "research",
            "goal": goal_id,
            "title": "Research a printable mascot bobblehead",
            "detail": "Find a sourced modelling path before any mesh is built.",
            "subject": "mascot bobblehead",
        }
    )

    result = initiative.record_plan(cfg, raw, goals_file=parsed, now=MOMENT)

    assert result["ok"] is True
    assert len(result["accepted"]) == 1
    listed = initiative.open_actions(cfg)
    assert len(listed) == 1
    assert listed[0]["kind"] == "research"
    assert listed[0]["goal"] == goal_id
    jobs = initiative.jobs(cfg, parsed)
    assert jobs[0]["id"] == f"initiative:{listed[0]['id']}"
    assert jobs[0]["class"] == work_queue.ANALYSE


def test_the_same_open_action_is_not_added_twice(tmp_path, monkeypatch):
    cfg, parsed = goals_file(tmp_path, monkeypatch)
    raw = plan(
        {
            "kind": "research",
            "goal": parsed.goals[0].id,
            "title": "Research the material",
            "subject": "PETG print settings",
        }
    )
    first = initiative.record_plan(cfg, raw, goals_file=parsed, now=MOMENT)
    second = initiative.record_plan(cfg, raw, goals_file=parsed, now=MOMENT)

    assert len(first["accepted"]) == 1
    assert second["accepted"] == []
    assert second["duplicates"]
    assert len(initiative.open_actions(cfg)) == 1


def test_a_proposal_action_becomes_one_owner_decision(tmp_path, monkeypatch):
    cfg, parsed = goals_file(tmp_path, monkeypatch)
    recorded = initiative.record(
        cfg,
        kind="proposal",
        goal=parsed.goals[0].id,
        title="Choose the listing price",
        detail="The measured margin leaves two viable prices.",
        now=MOMENT,
    )

    outcome = initiative.execute(cfg, recorded["action"]["id"], now=MOMENT)

    assert outcome["action"] == "queued_for_owner"
    items = needs_owner.open_items(cfg)
    assert len(items) == 1
    assert items[0]["kind"] == "initiative_proposal"
    assert items[0]["title"] == "Choose the listing price"
    assert initiative.open_actions(cfg) == []


def test_a_plan_with_no_valid_action_is_kept_for_the_owner(tmp_path, monkeypatch):
    cfg, parsed = goals_file(tmp_path, monkeypatch)
    raw = plan(
        {
            "kind": "upload",
            "goal": parsed.goals[0].id,
            "title": "Publish it",
            "detail": "This is outside the boundary.",
        }
    )

    result = initiative.record_plan(cfg, raw, goals_file=parsed, now=MOMENT)

    assert result["ok"] is True
    actions = initiative.open_actions(cfg)
    assert len(actions) == 1
    assert actions[0]["kind"] == "proposal"
    assert actions[0]["source"] == "planner_raw"
    assert "upload" in actions[0]["detail"]


def test_an_empty_plan_is_a_no_op_not_an_owner_item(tmp_path, monkeypatch):
    cfg, parsed = goals_file(tmp_path, monkeypatch)

    result = initiative.record_plan(cfg, "[]", goals_file=parsed, now=MOMENT)

    assert result["ok"] is True
    assert result["empty"] is True
    assert result["actions"] == []
    assert initiative.open_actions(cfg) == []
    assert needs_owner.open_items(cfg) == []


def test_the_queue_exposes_an_open_action_as_an_ordinary_job(tmp_path, monkeypatch):
    cfg, parsed = goals_file(tmp_path, monkeypatch)
    initiative.record(
        cfg,
        kind="research",
        goal=parsed.goals[0].id,
        title="Research the listing",
        subject="3D printed bobblehead",
        now=MOMENT,
    )
    book = SimpleNamespace(open_orders=list)

    plan = work_queue.queue(
        cfg,
        book=book,
        graph=Graph(str(tmp_path / "knowledge.db")),
        goals_file=parsed,
        now=MOMENT,
    )

    action_jobs = [job for job in plan["jobs"] if job["id"].startswith("initiative:")]
    assert len(action_jobs) == 1
    assert action_jobs[0]["eligible"] is True
    assert action_jobs[0]["goal"] == parsed.goals[0].id


