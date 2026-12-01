"""The opportunity queue: dedupe, backoff, transitions, leases and caps."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops.improve import store as store_mod
from faraday_ops.improve.store import OpportunityStore

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **values) -> None:
        self.moment = self.moment + timedelta(**values)


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 11, 30, 12, 0, tzinfo=UTC))


def make(tmp_path: Path, clock: Clock) -> OpportunityStore:
    return OpportunityStore(tmp_path / "improve.db", clock)


def _fingerprint(project: str, kind: str, cause: str) -> str:
    canonical = str(Path(project).expanduser().resolve())
    return hashlib.sha256(f"{canonical}\0{kind}\0{cause}".encode("utf-8")).hexdigest()


def _ready(store: OpportunityStore, project: str, cause: str, score: float = 1.0) -> str:
    row = store.add(project, "gap", f"title {cause}", cause=cause, score=score)
    item = row["id"]
    store.advance(item, "researched", "looked at the evidence")
    store.advance(item, "planned", "chose one option")
    evidence = {"before": 10, "after": 7}
    store.advance(item, "tested", "the measure improved", evidence=evidence)
    store.advance(item, "ready", "the measure improved", evidence=evidence)
    return item


# --------------------------------------------------------------------------
# add: identity, refresh and quiet periods
# --------------------------------------------------------------------------
def test_add_creates_one_row_and_refreshes_the_same_fingerprint(tmp_path, clock):
    store = make(tmp_path, clock)
    first = store.add("/tmp/../tmp/project", "failed_run", "old title", cause="boom", score=3)

    assert first["ok"] is True
    assert first["duplicate"] is False
    assert first["state"] == "seen"
    assert first["project"] == str(Path("/tmp/project").resolve())
    assert first["fingerprint"] == _fingerprint("/tmp/project", "failed_run", "boom")

    second = store.add(
        "/tmp/project", "failed_run", "new title", cause="boom",
        evidence={"count": 2}, score=4,
    )

    assert second["duplicate"] is True and second["id"] == first["id"]
    rows = store.list()
    assert len(rows) == 1
    assert rows[0]["title"] == "new title"
    assert rows[0]["evidence"]["count"] == 2
    assert rows[0]["score"] == 4


def test_a_declined_opportunity_is_quiet_for_sixty_days_then_returns(tmp_path, clock):
    store = make(tmp_path, clock)
    row = store.add("/tmp/project", "gap", "title", cause="one")
    store.advance(row["id"], "declined", "the owner said not now")

    clock.advance(days=59)
    still = store.add("/tmp/project", "gap", "title", cause="one")
    assert still["state"] == "declined" and still["duplicate"] is True

    clock.advance(days=2)
    again = store.add("/tmp/project", "gap", "title", cause="one")
    assert again["state"] == "seen"
    assert again["duplicate"] is True
    assert len(store.list()) == 1


def test_a_never_opportunity_is_quiet_for_good(tmp_path, clock):
    store = make(tmp_path, clock)
    row = store.add("/tmp/project", "gap", "title", cause="one")
    store.advance(row["id"], "never", "the owner ruled it out")

    clock.advance(days=3650)
    again = store.add("/tmp/project", "gap", "title", cause="one")
    assert again["state"] == "never"
    assert len(store.list()) == 1


def test_failed_retries_back_off_one_then_seven_then_thirty_days_then_ask(tmp_path, clock):
    store = make(tmp_path, clock)
    row = store.add("/tmp/project", "gap", "title", cause="one")
    item = row["id"]
    store.advance(item, "failed", "the check did not improve")

    clock.advance(hours=12)
    quiet = store.add("/tmp/project", "gap", "title", cause="one")
    assert quiet["state"] == "failed"
    assert quiet["attempts"] == 1

    clock.advance(days=2)
    second = store.add("/tmp/project", "gap", "title", cause="one")
    assert second["state"] == "seen"
    assert second["attempts"] == 1
    store.advance(item, "researched", "looked again")
    store.advance(item, "planned", "chose another check")
    store.advance(item, "failed", "the check still did not improve")
    assert _moment(store.get(item)["not_before"]) == clock.moment + timedelta(days=7)

    clock.advance(days=8)
    third = store.add("/tmp/project", "gap", "title", cause="one")
    assert third["state"] == "seen"
    store.advance(item, "researched", "looked once more")
    store.advance(item, "planned", "chose a final check")
    store.advance(item, "failed", "the final check did not improve")
    assert _moment(store.get(item)["not_before"]) == clock.moment + timedelta(days=30)

    clock.advance(days=31)
    retry = store.add("/tmp/project", "gap", "title", cause="one")
    assert retry["state"] == "seen"
    store.advance(item, "researched", "looked after the final delay")
    store.advance(item, "planned", "chose the last check")
    blocked = store.advance(item, "failed", "the final attempt failed")
    assert blocked["state"] == "blocked"
    assert blocked["history"][-1]["why"] == "asks the owner"
    store.advance(item, "never", "the owner ruled it out")
    assert store.add("/tmp/project", "gap", "title", cause="one")["state"] == "never"


def _moment(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# --------------------------------------------------------------------------
# advance: transitions and evidence
# --------------------------------------------------------------------------
def test_only_the_spec_transitions_are_allowed(tmp_path, clock):
    store = make(tmp_path, clock)
    item = store.add("/tmp/project", "gap", "title", cause="one")["id"]

    store.advance(item, "researched", "read the evidence")
    store.advance(item, "planned", "chose one option")

    with pytest.raises(store_mod.TransitionError):
        store.advance(item, "ready", "skip testing", evidence={"before": 1, "after": 0})
    with pytest.raises(store_mod.TransitionError):
        store.advance(item, "applied", "not the owner")
    with pytest.raises(store_mod.TransitionError):
        store.advance(item, "seen", "backwards")


def test_why_must_not_be_empty(tmp_path, clock):
    store = make(tmp_path, clock)
    item = store.add("/tmp/project", "gap", "title", cause="one")["id"]
    with pytest.raises(store_mod.TransitionError):
        store.advance(item, "researched", "   ")


def test_tested_and_ready_need_a_measure_or_a_named_test(tmp_path, clock):
    store = make(tmp_path, clock)
    item = store.add("/tmp/project", "gap", "title", cause="one")["id"]
    store.advance(item, "researched", "looked")
    store.advance(item, "planned", "planned")

    with pytest.raises(store_mod.EvidenceError):
        store.advance(item, "tested", "no measurement", evidence={})
    with pytest.raises(store_mod.EvidenceError):
        store.advance(item, "tested", "numbers unchanged", evidence={"before": 2, "after": 2})

    store.advance(item, "tested", "the number moved", evidence={"before": 4, "after": 2})
    store.advance(
        item,
        "ready",
        "the failing test passes",
        evidence={"test": "tests/test_x.py::test_y", "failed_before": True, "passed_after": True},
    )
    assert store.get(item)["state"] == "ready"


# --------------------------------------------------------------------------
# applied: owner only, single use, ten minutes
# --------------------------------------------------------------------------
def test_applied_needs_a_single_use_token_from_the_owner(tmp_path, clock):
    store = make(tmp_path, clock)
    item = _ready(store, "/tmp/project", "one")

    token = store.issue_approval(item)
    with pytest.raises(store_mod.ApprovalError):
        store.apply_by_owner(item, "not-the-token")

    applied = store.apply_by_owner(item, token)
    assert applied["state"] == "applied"

    with pytest.raises(store_mod.ApprovalError):
        store.apply_by_owner(item, token)


def test_an_approval_expires_after_ten_minutes(tmp_path, clock):
    store = make(tmp_path, clock)
    item = _ready(store, "/tmp/project", "one")
    token = store.issue_approval(item)

    clock.advance(minutes=11)
    with pytest.raises(store_mod.ApprovalError):
        store.apply_by_owner(item, token)

    second = store.issue_approval(item)
    assert store.apply_by_owner(item, second)["state"] == "applied"


def test_a_token_for_one_card_cannot_apply_another(tmp_path, clock):
    store = make(tmp_path, clock)
    first = _ready(store, "/tmp/project", "one")
    second = _ready(store, "/tmp/project", "two")
    token = store.issue_approval(first)

    with pytest.raises(store_mod.ApprovalError):
        store.apply_by_owner(second, token)


# --------------------------------------------------------------------------
# ready caps
# --------------------------------------------------------------------------
def test_at_most_three_ready_cards_per_project_and_the_next_stays_tested(tmp_path, clock):
    store = make(tmp_path, clock)
    for cause in ("one", "two", "three"):
        _ready(store, "/tmp/project", cause)

    extra = store.add("/tmp/project", "gap", "title four", cause="four")["id"]
    store.advance(extra, "researched", "r")
    store.advance(extra, "planned", "p")
    store.advance(extra, "tested", "t", evidence={"before": 2, "after": 1})
    store.advance(extra, "ready", "r", evidence={"before": 2, "after": 1})

    assert store.get(extra)["state"] == "tested"
    assert len([row for row in store.list(state="ready") if row["project"] == str(Path("/tmp/project").resolve())]) == 3


def test_at_most_twelve_ready_cards_in_all(tmp_path, clock):
    store = make(tmp_path, clock)
    for index in range(12):
        _ready(store, f"/tmp/project-{index // 3}", f"card-{index}")

    extra = store.add("/tmp/project-final", "gap", "title", cause="last")["id"]
    store.advance(extra, "researched", "r")
    store.advance(extra, "planned", "p")
    store.advance(extra, "tested", "t", evidence={"before": 2, "after": 1})
    store.advance(extra, "ready", "r", evidence={"before": 2, "after": 1})

    assert store.get(extra)["state"] == "tested"
    assert len(store.list(state="ready")) == 12


# --------------------------------------------------------------------------
# claim: fairness, per-project limit and expiring leases
# --------------------------------------------------------------------------
def test_claim_lets_projects_take_turns_weighted_by_goal_weight(tmp_path, clock):
    store = make(tmp_path, clock)
    store.add("/tmp/light", "gap", "light", cause="one", score=9, weight=1)
    store.add("/tmp/heavy", "gap", "heavy", cause="one", score=1, weight=2)

    first = store.claim("worker-1", 0)
    assert first["project"] == str(Path("/tmp/heavy").resolve())

    second = store.claim("worker-1", 0)
    assert second["project"] == str(Path("/tmp/light").resolve())


def test_claim_picks_the_highest_score_within_the_project(tmp_path, clock):
    store = make(tmp_path, clock)
    store.add("/tmp/project", "gap", "low", cause="low", score=1)
    high = store.add("/tmp/project", "gap", "high", cause="high", score=9)["id"]

    assert store.claim("worker", 0)["id"] == high


def test_claim_respects_the_per_project_limit(tmp_path, clock):
    store = make(tmp_path, clock)
    store.add("/tmp/project", "gap", "one", cause="one")
    store.add("/tmp/project", "gap", "two", cause="two")

    assert store.claim("worker", 1) is not None
    assert store.claim("worker", 1) is None

    clock.advance(hours=1)
    assert store.claim("worker-2", 1) is not None


def test_an_expired_lease_is_claimable_and_an_active_one_is_not(tmp_path, clock):
    store = make(tmp_path, clock)
    item = store.add("/tmp/project", "gap", "one", cause="one")["id"]

    assert store.claim("worker-1", 0, now=clock())["id"] == item
    assert store.claim("worker-2", 0, now=clock()) is None

    clock.advance(hours=1)
    assert store.claim("worker-2", 0, now=clock())["id"] == item


def test_claim_does_not_take_a_ready_card(tmp_path, clock):
    store = make(tmp_path, clock)
    _ready(store, "/tmp/project", "one")
    assert store.claim("worker", 0) is None


def test_two_real_processes_never_hold_the_same_row(tmp_path):
    path = tmp_path / "improve.db"
    parent = OpportunityStore(path)
    item = parent.add("/tmp/project", "gap", "one", cause="one")["id"]

    marker = tmp_path / "go"
    code = (
        "import sys, time\n"
        "from faraday_ops.improve.store import OpportunityStore\n"
        "db, worker, marker = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "while not __import__('os').path.exists(marker):\n"
        "    time.sleep(0.002)\n"
        "row = OpportunityStore(db).claim(worker, 0)\n"
        "print(row['id'] if row else '')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    children = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(path), worker, str(marker)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for worker in ("worker-a", "worker-b")
    ]
    marker.write_text("go", encoding="utf-8")
    outputs = [child.communicate(timeout=60)[0].strip() for child in children]

    assert [child.returncode for child in children] == [0, 0]
    assert sorted(outputs) == ["", item]
    assert parent.get(item)["lease_owner"] in ("worker-a", "worker-b")


# --------------------------------------------------------------------------
# expire, stats, prune, evidence
# --------------------------------------------------------------------------
def test_a_ready_card_expires_back_to_planned_after_thirty_days(tmp_path, clock):
    store = make(tmp_path, clock)
    item = _ready(store, "/tmp/project", "one")

    clock.advance(days=31)
    assert store.expire(now=clock()) == 1
    assert store.get(item)["state"] == "planned"


def test_stats_count_per_project_and_kind_with_an_acceptance_rate(tmp_path, clock):
    store = make(tmp_path, clock)
    applied = _ready(store, "/tmp/project", "applied-one")
    store.apply_by_owner(applied, store.issue_approval(applied))
    declined = store.add("/tmp/project", "gap", "declined", cause="declined")["id"]
    store.advance(declined, "declined", "not now")
    store.add("/tmp/project", "failed_run", "still open", cause="open")

    stats = store.stats()
    project = stats["projects"][str(Path("/tmp/project").resolve())]
    assert project["counts"].get("applied") == 1
    assert project["counts"].get("declined") == 1
    assert project["counts"].get("seen") == 1
    assert project["acceptance_rate"] == pytest.approx(0.5)
    assert stats["kinds"]["gap"]["counts"].get("applied") == 1


def test_prune_bounds_history_and_closed_rows(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(store_mod, "HISTORY_LIMIT", 3)
    monkeypatch.setattr(store_mod, "CLOSED_LIMIT", 2)
    store = make(tmp_path, clock)

    for index in range(5):
        row = store.add("/tmp/project", "gap", f"title {index}", cause=f"cause-{index}")
        store.advance(row["id"], "declined", "not now")
        clock.advance(days=61)

    report = store.prune()
    assert report["rows_deleted"] == 3
    for row in store.list():
        assert len(row["history"]) <= 3


def test_evidence_is_scrubbed_and_bounded(tmp_path, clock):
    store = make(tmp_path, clock)
    row = store.add(
        "/tmp/project",
        "failed_run",
        "title",
        cause="one",
        evidence={"api_key": "supersecretvalue123", "blob": "x" * 100000},
    )

    encoded = json.dumps(row["evidence"])
    assert "supersecretvalue123" not in encoded
    assert "[redacted]" in encoded
    assert len(encoded) <= store_mod.MAX_EVIDENCE_CHARS


def test_local_only_marker_survives_queue_storage(tmp_path, clock):
    store = make(tmp_path, clock)
    row = store.add(
        "/tmp/private-project",
        "failed_run",
        "title",
        cause="timeout",
        local_only=True,
    )

    assert row["local_only"] is True
    assert store.get(row["id"])["local_only"] is True


# --------------------------------------------------------------------------
# faults found in review
# --------------------------------------------------------------------------


def test_scanning_again_keeps_the_measured_proof_on_a_card(tmp_path, clock):
    store = make(tmp_path, clock)
    item = _ready(store, "/p", "c")
    row = store.add("/p", "gap", "again", cause="c", evidence={"count": 9, "ids": ["z"]})
    assert row["id"] == item
    assert row["state"] == "ready"
    assert row["evidence"]["before"] == 10
    assert row["evidence"]["after"] == 7


def test_a_problem_that_comes_back_after_a_fix_is_seen_again(tmp_path, clock):
    store = make(tmp_path, clock)
    item = store.add("/p", "gap", "t", cause="c", evidence={"ids": ["a"]})["id"]
    proof = {"before": 10, "after": 7}
    store.advance(item, "researched", "looked")
    store.advance(item, "planned", "chose")
    store.advance(item, "tested", "better", evidence=proof)
    store.advance(item, "ready", "better", evidence=proof)
    store.apply_by_owner(item, store.issue_approval(item))
    assert store.add("/p", "gap", "t", cause="c", evidence={"ids": ["a"]})["state"] == "applied"
    back = store.add("/p", "gap", "t", cause="c", evidence={"ids": ["a", "b"]})
    assert back["state"] == "seen"
    assert "came back" in back["history"][-1]["why"]


def test_a_private_project_cannot_lose_its_mark_by_being_scanned_again(tmp_path, clock):
    store = make(tmp_path, clock)
    store.add("/p", "gap", "t", cause="c", local_only=True)
    assert store.add("/p", "gap", "t", cause="c", local_only=False)["local_only"] is True


def test_pruning_never_forgets_a_never(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(store_mod, "CLOSED_LIMIT", 0)
    store = make(tmp_path, clock)
    kept = store.add("/p", "gap", "t", cause="c")["id"]
    store.advance(kept, "never", "owner said never")
    quiet = store.add("/p", "gap", "t", cause="d")["id"]
    store.advance(quiet, "declined", "not now")
    store.prune()
    assert store.get(kept)["state"] == "never"
    assert store.get(quiet)["state"] == "declined"
    clock.advance(days=61)
    store.prune()
    assert store.get(kept)["state"] == "never"
    assert store.get(quiet) is None


def test_pruning_drops_spent_approvals(tmp_path, clock):
    store = make(tmp_path, clock)
    item = _ready(store, "/p", "c")
    store.issue_approval(item)
    clock.advance(days=2)
    store.prune()
    connection = store._connect()
    assert connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    connection.close()


def test_a_worker_that_lost_its_lease_cannot_move_the_row(tmp_path, clock):
    store = make(tmp_path, clock)
    item = store.add("/p", "gap", "t", cause="c")["id"]
    store.claim("one", 0)
    clock.advance(minutes=store_mod.LEASE_MINUTES + 1)
    store.claim("two", 0)
    with pytest.raises(store_mod.TransitionError):
        store.advance(item, "researched", "late", worker="one")
    assert store.advance(item, "researched", "mine", worker="two")["state"] == "researched"
