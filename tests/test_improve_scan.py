from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from faraday_ops import cli
from faraday_ops.improve import scan as scan_mod
from faraday_ops.workbench.checkpoint import CheckpointStore
from faraday_ops.workbench.store import WorkbenchStore


def _workbench(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY, workspace TEXT, status TEXT, reason TEXT,
            budget TEXT, created_at TEXT, prompt TEXT
        );
        CREATE TABLE run_events (
            id INTEGER PRIMARY KEY, run_id TEXT, kind TEXT, data TEXT, created_at TEXT
        );
        CREATE TABLE approvals (
            id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, status TEXT, created_at TEXT,
            target TEXT, payload TEXT
        );
        """
    )
    return connection


def _reverted(home: Path, run_id: str, workspace: Path) -> None:
    """A real checkpoint, really restored: the store a revert leaves behind."""
    store = CheckpointStore(home / "rollback")
    target = workspace / "note.txt"
    target.write_text("before", encoding="utf-8")
    step = store.begin(run_id, workspace, ["note.txt"])
    target.write_text("after", encoding="utf-8")
    store.finish(run_id, step, workspace)
    store.restore(run_id, workspace)


def _plain(tmp_path: Path, monkeypatch) -> tuple[Path, Path, sqlite3.Connection]:
    home = tmp_path / "home"
    (home / "state").mkdir(parents=True)
    monkeypatch.setenv("FARADAY_HOME", str(home))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    project = tmp_path / "project"
    project.mkdir()
    return home, project, _workbench(home / "state" / "workbench.db")


def _run(database, run_id, workspace, reason, when, budget="{}"):
    database.execute(
        "INSERT INTO runs (id, workspace, status, reason, budget, created_at) VALUES (?, ?, 'failed', ?, ?, ?)",
        (run_id, str(workspace), reason, budget, when.isoformat()),
    )


def test_scan_reads_the_store_the_workbench_really_writes(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("FARADAY_HOME", str(home))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    project = tmp_path / "project"
    project.mkdir()
    store = WorkbenchStore()
    store.migrate()
    for name in ("a", "b"):
        store.create_run(name, workspace=str(project), status="failed", reason="step budget spent (40)")

    found = scan_mod.scan({}, [str(project)])["opportunities"]

    assert [(item["cause"], item["evidence"]["count"]) for item in found] == [("failed:step_budget", 2)]


def test_a_missing_run_store_is_said_out_loud(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    project = tmp_path / "project"
    project.mkdir()
    result = scan_mod.scan({}, [str(project)])
    assert [item["source"] for item in result["problems"]] == ["workbench"]


def test_a_run_in_a_worktree_counts_for_its_project(tmp_path: Path, monkeypatch):
    now = datetime(2026, 11, 30, tzinfo=UTC)
    _, project, database = _plain(tmp_path, monkeypatch)
    inner = project / ".worktrees" / "feature"
    _run(database, "a", inner, "tool_loop", now)
    _run(database, "b", project, "tool_loop: fs_read", now)
    _run(database, "c", tmp_path / "project-other", "tool_loop", now)
    database.commit()
    database.close()
    (item,) = scan_mod.scan({}, [str(project)], now)["opportunities"]
    assert item["project"] == str(project)
    assert sorted(item["evidence"]["ids"]) == ["a", "b"]


def test_old_failures_do_not_count_for_ever(tmp_path: Path, monkeypatch):
    now = datetime(2026, 11, 30, tzinfo=UTC)
    _, project, database = _plain(tmp_path, monkeypatch)
    for name in ("a", "b"):
        _run(database, name, project, "tool_loop", now - timedelta(days=31))
    database.commit()
    database.close()
    assert scan_mod.scan({}, [str(project)], now)["opportunities"] == []


def test_each_real_failure_reason_has_its_own_cause():
    reasons = {
        "step budget spent (40)": "step_budget",
        "runtime budget spent": "time_budget",
        "model returned no text or tool call": "empty_reply",
        "tool_loop": "tool_loop",
        "model_error: HTTP 500": "model_error",
        "approval_denied": "approval_denied",
        "the process that owned this run is gone": "process_lost",
        "": "no_reason",
        "SECRET words": "other",
    }
    assert {text: scan_mod._reason_code(text) for text in reasons} == reasons


def test_scan_uses_safe_aggregates_and_marks_private_projects_local_only(
    tmp_path: Path, monkeypatch
):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    monkeypatch.setenv("FARADAY_HOME", str(data))
    (data / "state").mkdir(parents=True, exist_ok=True)
    own = tmp_path / "faraday"
    own.mkdir()
    public = tmp_path / "public"
    public.mkdir()
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr(scan_mod.config_mod, "REPO_ROOT", own)
    monkeypatch.setattr(
        scan_mod.gaps_mod,
        "scan",
        lambda cfg, root: {
            "candidates": [{"id": "GAP-1"}, {"id": "GAP-2"}],
        },
    )
    monkeypatch.setattr(
        scan_mod.goals_mod,
        "load",
        lambda cfg: SimpleNamespace(
            missing=False,
            goals=[
                scan_mod.goals_mod.Goal(
                    id="goal-behind",
                    title="Goal",
                    line=1,
                    metric="metric",
                    target="5",
                    source="release",
                    direction="up",
                )
            ]
        ),
    )
    monkeypatch.setattr(
        scan_mod.goals_mod,
        "_measure",
        lambda cfg, metric, source, now: {"measured": True, "value": 2},
    )

    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    database = _workbench(data / "state" / "workbench.db")
    database.executemany(
        "INSERT INTO runs (id, workspace, status, reason, budget, created_at, prompt) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("run-a", str(public), "failed", "timeout", "{}", now.isoformat(), "PROMPT_SECRET"),
            ("run-b", str(public), "failed", "timeout", "{}", now.isoformat(), "OTHER_SECRET"),
            (
                "private-run",
                str(private),
                "failed",
                "timeout",
                '{"private": true}',
                now.isoformat(),
                "PRIVATE_PROMPT",
            ),
        ],
    )
    for run_id in ("run-a", "run-b", "private-run"):
        _reverted(data, run_id, public)
    database.executemany(
        "INSERT INTO approvals (id, run_id, kind, status, created_at, target, payload) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (f"approval-{index}", "run-a", "write", "denied", now.isoformat(), "PRIVATE_TARGET", "PRIVATE_PAYLOAD")
            for index in range(3)
        ],
    )
    database.commit()
    database.close()

    needs_owner = data / "needs_owner.jsonl"
    needs_owner.write_text(
        json.dumps(
            {
                "id": "owner-1",
                "status": "open",
                "kind": "decision",
                "created_at": (now - timedelta(days=8)).isoformat(),
                "title": "OWNER_TITLE_SECRET",
                "detail": "OWNER_DETAIL_SECRET",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = scan_mod.scan(
        {},
        [
            {"path": str(own)},
            {"path": str(public)},
            {"path": str(private), "private": True},
        ],
        now,
    )

    rows = result["opportunities"]
    assert any(row["kind"] == "failed_run" and row["evidence"]["count"] == 2 for row in rows)
    assert any(row["kind"] == "reverted_turn" for row in rows)
    assert any(row["kind"] == "denied_approval" and row["evidence"]["count"] == 3 for row in rows)
    assert any(row["kind"] == "needs_owner" for row in rows)
    assert any(row["kind"] == "goal_gap" for row in rows)
    assert any(row["kind"] == "faraday_gap" for row in rows)
    assert all(row["source"] for row in rows)
    assert all(row["local_only"] for row in rows if row["project"] == str(private.resolve()))

    evidence = json.dumps(rows)
    for forbidden in (
        "private-run",
        "PROMPT_SECRET",
        "OTHER_SECRET",
        "PRIVATE_PROMPT",
        "PRIVATE_EVENT_TEXT",
        "PRIVATE_TARGET",
        "PRIVATE_PAYLOAD",
        "OWNER_TITLE_SECRET",
        "OWNER_DETAIL_SECRET",
    ):
        assert forbidden not in evidence
    assert result["projects"] == [
        {"path": str(own.resolve()), "local_only": False},
        {"path": str(public.resolve()), "local_only": False},
        {"path": str(private.resolve()), "local_only": True},
    ]


def test_scan_reports_an_unreadable_source(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    monkeypatch.setenv("FARADAY_HOME", str(data))
    (data / "state").mkdir(parents=True, exist_ok=True)
    (data / "state" / "workbench.db").write_bytes(b"not a database")
    project = tmp_path / "project"
    project.mkdir()

    result = scan_mod.scan({}, [str(project)], datetime(2026, 11, 30, tzinfo=UTC))

    assert result["opportunities"] == []
    assert any(problem["source"] == "workbench" for problem in result["problems"])


def test_cli_dry_run_does_not_open_the_opportunity_store(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(
        cli.improve_scan_mod,
        "scan",
        lambda cfg, projects: {"opportunities": [], "problems": []},
    )

    def forbidden_store(*args, **kwargs):
        raise AssertionError("dry-run must not initialize or write the opportunity store")

    monkeypatch.setattr(cli, "OpportunityStore", forbidden_store)
    args = cli.build_parser().parse_args(
        ["improve", "scan", "--dry-run", "--project", str(project), "--json"]
    )

    assert cli.cmd_improve({}, args) == 0
    assert not data.exists()
