"""Test for W9 / item 8 — dismissed failure is not overwritten in the report.

Defect: the except branch set a failure line, then the following `if sha:`
replaced it unconditionally.  Fix: store the dismissal error in its own
field ``dismiss_failed`` on the Result so callers can inspect it.
"""
from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from faraday_ops.planrun import Result, run_plan


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_plan(tmp_path: Path) -> Path:
    """Write a minimal plan file and return its path."""
    plan = tmp_path / "plan.md"
    plan.write_text(
        textwrap.dedent("""\
        ## T1. Do nothing

        ### Task 1: noop
        echo hello
        """),
        encoding="utf-8",
    )
    return plan


def _ok_runner(_prompt: str, _workspace: Path, _until: str) -> int:
    """Runner that always succeeds."""
    return 0


@dataclass
class _FakeWorker:
    path: Path
    branch: str = "faraday/worker-t1"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestDismissFailedField:
    """The Result dataclass must carry a dismiss_failed field."""

    def test_result_has_dismiss_failed(self):
        r = Result(
            ident="T1", title="Test", status="ok", tries=1, commit="abc123", note="- T1 Test: ok"
        )
        assert hasattr(r, "dismiss_failed")
        assert r.dismiss_failed == ""

    def test_result_dismiss_failed_populated(self):
        r = Result(
            ident="T1",
            title="Test",
            status="ok",
            tries=1,
            commit="abc123",
            note="- T1 Test: ok",
            dismiss_failed="worktree dismiss failed: boom",
        )
        assert r.dismiss_failed == "worktree dismiss failed: boom"


class TestDismissFailureNotOverwritten:
    """When dismissal fails, the Result must carry the error in dismiss_failed."""

    def test_dismiss_failure_preserved(self, tmp_path: Path):
        plan = _write_plan(tmp_path)
        workspace = tmp_path / "ws"
        workspace.mkdir()

        fake_wt = tmp_path / "fake_worktree"
        fake_wt.mkdir()

        with patch("faraday_ops.planrun.git_commit", return_value="abc123"):
            with patch(
                "faraday_ops.plan_workers.create_worker_worktree",
                return_value=_FakeWorker(path=fake_wt),
            ):
                with patch(
                    "faraday_ops.plan_workers.scoped_git_commit",
                    return_value="abc123",
                ):
                    with patch(
                        "faraday_ops.plan_workers.boss_merge_worker",
                    ) as mock_merge:
                        from faraday_ops.plan_workers import MergeResult

                        mock_merge.return_value = MergeResult(merged=True, reason="", commit="def456")
                        with patch(
                            "faraday_ops.plan_workers.dismiss_worker_worktree",
                            side_effect=RuntimeError("dismiss boom"),
                        ):
                            results = run_plan(
                                plan,
                                workspace,
                                runner=_ok_runner,
                                use_worktrees=True,
                                worktrees_root=tmp_path / "worktrees",
                            )

        # The plan has 2 tasks (heading + task), so expect 2 results.
        assert len(results) == 2
        r = results[0]
        assert r.status == "ok"
        assert r.commit == "def456"
        # The dismiss_failed field must NOT be empty when dismissal errored.
        assert r.dismiss_failed != ""
        assert "dismiss" in r.dismiss_failed.lower()

    def test_dismiss_success_clears_field(self, tmp_path: Path):
        """When dismissal succeeds, dismiss_failed should remain empty."""
        plan = _write_plan(tmp_path)
        workspace = tmp_path / "ws"
        workspace.mkdir()

        fake_wt = tmp_path / "fake_worktree_ok"
        fake_wt.mkdir()

        with patch("faraday_ops.planrun.git_commit", return_value="abc123"):
            with patch(
                "faraday_ops.plan_workers.create_worker_worktree",
                return_value=_FakeWorker(path=fake_wt),
            ):
                with patch(
                    "faraday_ops.plan_workers.scoped_git_commit",
                    return_value="abc123",
                ):
                    with patch(
                        "faraday_ops.plan_workers.boss_merge_worker",
                    ) as mock_merge:
                        from faraday_ops.plan_workers import MergeResult

                        mock_merge.return_value = MergeResult(merged=True, reason="", commit="def456")
                        # Mock dismiss to succeed (no exception).
                        with patch("faraday_ops.plan_workers.dismiss_worker_worktree"):
                            results = run_plan(
                                plan,
                                workspace,
                                runner=_ok_runner,
                                use_worktrees=True,
                                worktrees_root=tmp_path / "worktrees",
                            )

        assert len(results) == 2
        r = results[0]
        assert r.status == "ok"
        assert r.commit == "def456"
        # Dismissal succeeded, so dismiss_failed should be empty.
        assert r.dismiss_failed == ""


class TestDismissFailureInNote:
    """The note line must also mention the dismissal failure."""

    def test_note_contains_dismiss_error(self, tmp_path: Path):
        plan = _write_plan(tmp_path)
        workspace = tmp_path / "ws"
        workspace.mkdir()

        fake_wt = tmp_path / "fake_worktree_note"
        fake_wt.mkdir()

        with patch("faraday_ops.planrun.git_commit", return_value="abc123"):
            with patch(
                "faraday_ops.plan_workers.create_worker_worktree",
                return_value=_FakeWorker(path=fake_wt),
            ):
                with patch(
                    "faraday_ops.plan_workers.scoped_git_commit",
                    return_value="abc123",
                ):
                    with patch(
                        "faraday_ops.plan_workers.boss_merge_worker",
                    ) as mock_merge:
                        from faraday_ops.plan_workers import MergeResult

                        mock_merge.return_value = MergeResult(merged=True, reason="", commit="def456")
                        with patch(
                            "faraday_ops.plan_workers.dismiss_worker_worktree",
                            side_effect=RuntimeError("dismiss boom"),
                        ):
                            results = run_plan(
                                plan,
                                workspace,
                                runner=_ok_runner,
                                use_worktrees=True,
                                worktrees_root=tmp_path / "worktrees",
                            )

        assert len(results) == 2
        r = results[0]
        # The note should contain the dismiss failure text.
        assert "dismiss" in r.note.lower() or "fail" in r.note.lower()


def test_a_plan_without_worktrees_still_reports_its_commit(tmp_path: Path):
    """The default path (no worker worktree) must not crash while writing the report line."""
    plan = _write_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    results = run_plan(plan, workspace, runner=_ok_runner, commit=lambda _ws, _title: "abc123")
    assert results and results[0].status == "ok"
    assert results[0].commit == "abc123"
    assert results[0].dismiss_failed == ""
