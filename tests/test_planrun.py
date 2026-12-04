from faraday_ops import planrun
import subprocess
from pathlib import Path
from typing import Callable


def test_both_heading_styles():
    text = (
        "## A1. First thing\n"
        "line one\n"
        "line two\n"
        "### Task 2: Second thing\n"
        "body line\n"
        "## E3. Third\n"
    )
    tasks = planrun.parse_plan(text)
    assert len(tasks) == 3
    assert [t.ident for t in tasks] == ["A1", "2", "E3"]
    assert [t.title for t in tasks] == ["First thing", "Second thing", "Third"]
    assert tasks[0].body == "line one\nline two"


def test_other_headings_end_a_task_and_are_not_tasks():
    text = (
        "## B1. Real task\n"
        "do it\n"
        "## Later, after owner decisions\n"
        "- F1 something\n"
    )
    tasks = planrun.parse_plan(text)
    assert len(tasks) == 1
    assert tasks[0].ident == "B1"
    assert tasks[0].body == "do it"


def test_text_before_the_first_task_is_ignored():
    text = (
        "# Plan\n"
        "Some intro paragraph.\n"
        "\n"
        "## C1. Only\n"
    )
    tasks = planrun.parse_plan(text)
    assert len(tasks) == 1
    assert tasks[0].ident == "C1"


def test_empty_plan_gives_no_tasks():
    assert planrun.parse_plan("# nothing") == []


# ---------------------------------------------------------------------------
# Helpers for run_plan tests
# ---------------------------------------------------------------------------


def make_plan(tmp_path: Path) -> Path:
    plan = tmp_path / "plan.md"
    plan.write_text(
        "## A1. First thing\n"
        "Do the first.\n"
        "## A2. Second thing\n"
        "Do the second.\n"
    )
    return plan


def fake_runner(codes: list[int]) -> tuple[Callable, list]:
    """Return (runner, calls) where runner pops the next exit code."""
    idx = [0]
    calls: list[tuple[str, Path, str]] = []

    def runner(prompt: str, workspace: Path, until: str = "") -> int:
        code = codes[idx[0]]
        idx[0] += 1
        calls.append((prompt, workspace, until))
        return code

    return runner, calls


def fake_commit() -> tuple[Callable, list]:
    """Return (commit_fn, commits) where commit appends to a list."""
    commits: list[tuple[Path, str]] = []

    def commit(workspace: Path, title: str) -> str:
        commits.append((workspace, title))
        return "abc123"

    return commit, commits


# ---------------------------------------------------------------------------
# run_plan tests
# ---------------------------------------------------------------------------

def test_each_task_runs_and_commits_once(tmp_path: Path):
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runner, calls = fake_runner([0, 0])
    commit_fn, commits = fake_commit()

    results = planrun.run_plan(plan, workspace, runner=runner, commit=commit_fn)

    assert len(results) == 2
    assert [r.status for r in results] == ["ok", "ok"]
    assert [r.tries for r in results] == [1, 1]
    assert commits[0][1] == "First thing"
    assert commits[1][1] == "Second thing"
    # prompt of first call contains task body and title
    assert "Do the first." in calls[0][0]
    assert "First thing" in calls[0][0]
    # results file has exactly two lines
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert len(lines) == 2
    assert lines[0] == "- A1 First thing: ok after 1 try, commit abc123"


def test_a_failed_try_is_retried(tmp_path: Path):
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runner, calls = fake_runner([1, 1, 0, 0])
    commit_fn, commits = fake_commit()

    results = planrun.run_plan(plan, workspace, runner=runner, commit=commit_fn)

    assert len(results) == 2
    first = results[0]
    assert first.status == "ok"
    assert first.tries == 3
    # line says "ok after 3 tries"
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "ok after 3 tries" in lines[0]


def test_three_failures_stop_the_plan(tmp_path: Path):
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runner, calls = fake_runner([1, 1, 1])
    commit_fn, commits = fake_commit()

    results = planrun.run_plan(plan, workspace, runner=runner, commit=commit_fn)

    assert len(results) == 1
    assert results[0].status == "failed"
    assert len(calls) == 3  # only 3 runner calls
    assert len(commits) == 0  # no commit
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "- A1 First thing: failed after 3 tries (last exit 1)" in lines[0]
    # second task never ran — only one result
    assert len(results) == 1


def test_a_stop_file_stops_before_the_next_task(tmp_path: Path):
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def stop_runner(prompt: str, workspace: Path, until: str = "") -> int:
        workspace.joinpath("STOP").write_text("x")
        return 0

    commit_fn, commits = fake_commit()

    results = planrun.run_plan(plan, workspace, runner=stop_runner, commit=commit_fn)

    assert len(results) == 2
    assert results[0].status == "ok"
    assert results[1].status == "stopped"
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "- A2 Second thing: stopped, STOP file found" in lines[1]
    # runner was called once (only the first task)
    # first task committed, second never ran
    assert len(commits) == 1


def test_refused_run_stops_without_retry(tmp_path: Path):
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runner, calls = fake_runner([2])
    commit_fn, commits = fake_commit()

    results = planrun.run_plan(plan, workspace, runner=runner, commit=commit_fn)

    assert len(results) == 1
    assert results[0].status == "stopped"
    assert len(calls) == 1
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "- A1 First thing: stopped, approval it cannot give (exit 2)" in lines[0]


def test_a_rerun_skips_tasks_already_ok(tmp_path: Path):
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    # First run: A1 ok, A2 fails three times
    runner1, calls1 = fake_runner([0, 1, 1, 1])
    commit_fn1, commits1 = fake_commit()
    results1 = planrun.run_plan(plan, workspace, runner=runner1, commit=commit_fn1)

    assert len(results1) == 2
    assert results1[0].status == "ok"
    assert results1[1].status == "failed"

    # Second run: only A2 should be attempted (A1 already ok)
    runner2, calls2 = fake_runner([0])
    commit_fn2, commits2 = fake_commit()
    results2 = planrun.run_plan(plan, workspace, runner=runner2, commit=commit_fn2)

    assert len(results2) == 2
    # The second run makes one runner call whose prompt contains "Do the second."
    assert len(calls2) == 1
    assert "Do the second." in calls2[0][0]
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    # Should have: A1 ok, A2 failed, A2 ok
    assert any("A1" in line and "ok" in line for line in lines)
    assert any("A2" in line and "failed" in line for line in lines)
    assert any("A2" in line and "ok" in line for line in lines)


# ---------------------------------------------------------------------------
# git_commit tests
# ---------------------------------------------------------------------------


def _repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)
    return path


def test_git_commit_commits_changes_with_the_title(tmp_path: Path):
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("x")
    sha = planrun.git_commit(repo, "Add the thing")
    assert sha != ""
    log_out = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
        capture_output=True, text=True, check=True,
    )
    assert log_out.stdout.strip() == "Add the thing"
    full_hash = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert full_hash.startswith(sha)


def test_git_commit_with_nothing_changed_returns_empty(tmp_path: Path):
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("x")
    planrun.git_commit(repo, "Add the thing")
    sha2 = planrun.git_commit(repo, "Nothing")
    assert sha2 == ""
    count = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--count", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert count == "1"


def test_run_plan_missing_file_raises_clean_file_not_found(tmp_path: Path):
    import pytest

    missing = tmp_path / "does-not-exist.md"
    ws = tmp_path / "ws"
    ws.mkdir()
    with pytest.raises(FileNotFoundError, match="plan file not found"):
        planrun.run_plan(missing, ws, runner=lambda *_a: 0, commit=lambda *_a: "")
    assert not (tmp_path / "PLAN-RESULTS.md").exists()


def test_git_commit_raises_when_git_add_fails(tmp_path: Path, monkeypatch):
    import pytest

    repo = _repo(tmp_path)

    def fake_run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 128, stdout="", stderr="fatal: index lock")

    monkeypatch.setattr(planrun.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="git add failed"):
        planrun.git_commit(repo, "Add the thing")
