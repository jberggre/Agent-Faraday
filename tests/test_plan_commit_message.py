"""Tests for the commit message the plan runner writes (plan task C1).

Defect (measured 2026-12-10): every commit the plan runner made on 2026-12-10
had a subject and no body, because it commits with the step title alone, and
AGENTS.md asks for one or two sentences on why.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from faraday_ops import plan_parse, planrun


# ---------------------------------------------------------------------------
# commit_message
# ---------------------------------------------------------------------------


def test_a_why_line_becomes_the_commit_body():
    tasks = plan_parse.parse_plan("## A1. Title\nWhy: The cache leaked into HOME.\n")
    assert len(tasks) == 1
    assert plan_parse.commit_message(tasks[0]) == "Title\n\nThe cache leaked into HOME."


def test_no_why_line_gives_the_title_alone():
    tasks = plan_parse.parse_plan("## A1. Title\nDo the thing.\n")
    assert len(tasks) == 1
    assert plan_parse.commit_message(tasks[0]) == "Title"


def test_an_empty_why_line_gives_the_title_alone():
    tasks = plan_parse.parse_plan("## A1. Title\nWhy:\n")
    assert len(tasks) == 1
    assert plan_parse.commit_message(tasks[0]) == "Title"


def test_only_the_first_why_line_counts():
    tasks = plan_parse.parse_plan(
        "## A1. Title\n"
        "Why: The first reason.\n"
        "Why: The second reason.\n"
    )
    assert len(tasks) == 1
    assert plan_parse.commit_message(tasks[0]) == "Title\n\nThe first reason."


# ---------------------------------------------------------------------------
# run_plan commits with the why body
# ---------------------------------------------------------------------------


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "init.txt").write_text("initial\n")
    subprocess.run(["git", "-C", str(repo), "add", "init.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return repo


def test_run_plan_commits_with_the_why_body(tmp_path: Path):
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    plan.write_text(
        "## A1. First thing\n"
        "Why: The cache leaked into HOME.\n",
        encoding="utf-8",
    )

    def runner(prompt: str, workspace: Path, until: str = "") -> int:
        (workspace / "new.txt").write_text("value = 1\n")
        return 0

    results = planrun.run_plan(plan, repo, runner=runner, commit=None)

    assert len(results) == 1
    assert results[0].status == "ok"
    assert results[0].title == "First thing"

    body = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%B"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert body.strip() == "First thing\n\nThe cache leaked into HOME."