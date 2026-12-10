"""Tests for plan parsing: ids, subheadings, code fences, intro and per-step until.

Defect (measured 2026-12-06, re-read 2026-12-10): parse_plan in planrun.py
dropped ids with a letter suffix ("## S2b."), treated "### Details" and
"# install" inside a code block as step-ending headings, dropped the text
before the first step, and ignored a step's own "Until:" line.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import plan_parse, planrun


# ---------------------------------------------------------------------------
# parse_plan
# ---------------------------------------------------------------------------


def test_a_step_id_with_a_letter_suffix_is_a_step():
    tasks = plan_parse.parse_plan("## S2b. Do it\nbody line\n")
    assert len(tasks) == 1
    assert tasks[0].ident == "S2b"
    assert tasks[0].title == "Do it"
    assert tasks[0].body == "body line"


def test_a_subheading_stays_in_the_step():
    text = (
        "## A1. X\n"
        "first body line\n"
        "### Details\n"
        "detail body line\n"
    )
    tasks = plan_parse.parse_plan(text)
    assert len(tasks) == 1
    assert tasks[0].ident == "A1"
    assert "### Details" in tasks[0].body
    assert "detail body line" in tasks[0].body


def test_a_hash_line_in_a_code_block_stays_in_the_step():
    text = (
        "## A1. X\n"
        "```bash\n"
        "# install\n"
        "pip install x\n"
        "```\n"
    )
    tasks = plan_parse.parse_plan(text)
    assert len(tasks) == 1
    assert "# install" in tasks[0].body
    assert "pip install x" in tasks[0].body


def test_text_before_the_first_step_is_the_intro():
    text = (
        "# Plan\n"
        "\n"
        "Rules: never delete a test.\n"
        "\n"
        "## A1. X\n"
        "body\n"
    )
    assert plan_parse.parse_intro(text) == "Rules: never delete a test."


def test_a_step_like_heading_that_does_not_parse_is_an_error():
    with pytest.raises(ValueError, match="## 12. Title"):
        plan_parse.parse_plan("## 12. Title\nbody\n")


def test_a_step_until_line_is_that_steps_check(tmp_path: Path):
    plan = tmp_path / "plan.md"
    plan.write_text(
        "## A1. First\n"
        "Until: true\n"
        "do the first\n"
        "## A2. Second\n"
        "do the second\n",
        encoding="utf-8",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()

    seen: list[str] = []

    def runner(prompt: str, ws: Path, until: str) -> int:
        seen.append(until)
        return 0

    results = planrun.run_plan(plan, workspace, until="global-check", runner=runner, commit=lambda *_a: "abc123")

    assert [r.status for r in results] == ["ok", "ok"]
    assert seen == ["true", "global-check"]


def test_run_plan_puts_the_intro_in_every_prompt(tmp_path: Path):
    plan = tmp_path / "plan.md"
    plan.write_text(
        "# Plan\n"
        "\n"
        "Rules: never delete a test.\n"
        "\n"
        "## A1. First\n"
        "do the first\n"
        "## A2. Second\n"
        "do the second\n",
        encoding="utf-8",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()

    prompts: list[str] = []

    def runner(prompt: str, ws: Path, until: str) -> int:
        prompts.append(prompt)
        return 0

    results = planrun.run_plan(plan, workspace, runner=runner, commit=lambda *_a: "abc123")

    assert [r.status for r in results] == ["ok", "ok"]
    assert len(prompts) == 2
    for prompt in prompts:
        assert prompt.startswith("Rules: never delete a test.")


# ---------------------------------------------------------------------------
# planrun keeps parse_plan and Task working
# ---------------------------------------------------------------------------


def test_planrun_reexports_the_parser_and_task():
    assert planrun.parse_plan is plan_parse.parse_plan
    assert planrun.Task is plan_parse.Task