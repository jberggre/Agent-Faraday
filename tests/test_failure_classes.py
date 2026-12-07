"""O7: Classify and count unattended run failures by failure class."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from faraday_ops.workbench import failure, review, store


def _tool_event(tool: str, *, ok: bool, error: str = "") -> dict:
    return {
        "kind": "run.tool",
        "data": {
            "tool": tool,
            "arguments": {"command": "pytest -q"},
            "target": "pytest -q",
            "result": {"ok": ok, "error": error},
        },
    }


def test_command_timeout_overrides_masked_step_budget_or_tool_loop() -> None:
    events = [_tool_event("shell_run", ok=False, error="command exceeded 60s")]
    assert failure.classify_run_failure("step budget spent (100)", events) == "command_timeout"
    assert failure.classify_run_failure("tool_loop: shell_run repeated 8 times", events) == "command_timeout"
    git_timeout = [_tool_event("git_status", ok=False, error="git exceeded 60s")]
    assert failure.classify_run_failure("step budget spent (60)", git_timeout) == "command_timeout"


def test_delegate_quota_exceeded_is_not_misclassified_as_command_timeout() -> None:
    quota = [
        _tool_event(
            "delegate",
            ok=False,
            error="all delegation providers failed: You have exceeded your monthly quota",
        )
    ]
    assert failure.classify_run_failure("step budget spent (60)", quota) == "step_budget"


def test_reason_classes_without_timeout_events() -> None:
    assert failure.classify_run_failure("step budget spent (60)") == "step_budget"
    assert failure.classify_run_failure("runtime budget spent (1800s)") == "runtime_timeout"
    assert failure.classify_run_failure("timed out after 1800s") == "runtime_timeout"
    assert failure.classify_run_failure("tool_loop: fs_read repeated") == "tool_loop"
    assert failure.classify_run_failure("policy_refused: shell.network") == "policy_refused"
    assert failure.classify_run_failure("model returned no text or tool call") == "empty_model"
    assert failure.classify_run_failure("model_error: timed out (after 3 attempts)") == "model_error"
    assert failure.classify_run_failure("something unexpected") == "other"
    assert failure.classify_run_failure("") == "other"


def test_review_exposes_failure_class() -> None:
    run = {"id": "run-1", "status": "failed", "reason": "step budget spent (100)", "prompt": "check", "created_at": "2026-12-06T00:00:00Z", "updated_at": "2026-12-06T00:01:00Z"}
    out = review.review(run, [_tool_event("test_run", ok=False, error="command exceeded 60s")], [])
    assert out["failure_class"] == "command_timeout"


def test_count_failure_classes_reads_workbench_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "workbench.db"
    wb = store.WorkbenchStore(db_path)
    wb.migrate()
    now = "2026-12-06T00:00:00Z"
    with sqlite3.connect(wb.path) as conn:
        rows = [
            ("r1", "failed", "step budget spent (100)"),
            ("r2", "failed", "step budget spent (60)"),
            ("r3", "cancelled", "timed out after 1800s"),
            ("r4", "failed", "model returned no text or tool call"),
            ("r5", "succeeded", "completed"),
        ]
        for rid, status, reason in rows:
            conn.execute(
                "INSERT INTO runs (id, status, reason, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (rid, status, reason, now, now),
            )
        conn.execute(
            "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                "r1",
                1,
                "run.tool",
                json.dumps({"tool": "shell_run", "result": {"ok": False, "error": "command exceeded 60s"}}),
                now,
            ),
        )
        conn.commit()

    counts = failure.count_failure_classes(db_path)
    assert counts == {
        "command_timeout": 1,
        "step_budget": 1,
        "runtime_timeout": 1,
        "empty_model": 1,
    }
    assert failure.count_failure_classes(tmp_path / "missing.db") == {}
