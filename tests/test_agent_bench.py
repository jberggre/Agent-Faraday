"""The agentic benchmark: real workspaces, the real loop, a check command."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops import agent_bench, budget
from faraday_ops.workbench.model import FakeModel, ModelReply

from tests.conftest import requires_sandbox

TASKS = {
    "version": 1,
    "tasks": [
        {
            "id": "fix-add",
            "title": "Fix an off-by-one",
            "prompt": "Make test_add pass.",
            "files": {
                "calc.py": "def add(a, b):\n    return a + b + 1\n",
                "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 2) == 4\n",
            },
            "check": [sys.executable, "-c", "from calc import add; assert add(2, 2) == 4"],
        }
    ],
}


def _fixing_model():
    return FakeModel(
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "calc.py"}}]),
            ModelReply(tool_calls=[{"name": "fs_patch", "arguments": {"path": "calc.py", "old": "a + b + 1", "new": "a + b"}}]),
            ModelReply(text="fixed"),
        ]
    )


def _lazy_model():
    return FakeModel([ModelReply(text="looks fine to me")])


def _run(tmp_path: Path, model):
    return agent_bench.run(
        {},
        TASKS,
        model_factory=lambda _cfg, _agent: model,
        work_root=tmp_path / "bench",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
        store_path=tmp_path / "wb.db",
    )


def test_a_fixed_task_passes_its_check(tmp_path: Path) -> None:
    report = _run(tmp_path, _fixing_model())
    row = report["results"][0]
    assert row["id"] == "fix-add"
    assert row["passed"] is True
    assert row["steps"] == 3
    assert row["status"] == "succeeded"
    assert report["pass_rate"] == 1.0
    assert report["digest"]


def test_an_unfixed_task_fails_its_check(tmp_path: Path) -> None:
    report = _run(tmp_path, _lazy_model())
    assert report["results"][0]["passed"] is False
    assert report["pass_rate"] == 0.0


def test_the_shipped_task_file_is_well_formed() -> None:
    tasks = agent_bench.load_tasks()
    assert len(tasks["tasks"]) >= 5
    for task in tasks["tasks"]:
        assert {"id", "prompt", "files", "check"} <= set(task)


@requires_sandbox
def test_every_shipped_check_fails_before_the_work(tmp_path: Path) -> None:
    """A check that passes on the untouched project would score free passes."""
    for task in agent_bench.load_tasks()["tasks"]:
        workspace = agent_bench._materialise(task, tmp_path)
        passed, _ = agent_bench._check(task, workspace)
        assert passed is False, task["id"]


def test_the_benchmark_refuses_to_run_without_a_sandbox(tmp_path: Path, monkeypatch) -> None:
    import pytest

    from faraday_ops.workbench import sandbox

    monkeypatch.setattr(sandbox, "available", lambda: False)
    with pytest.raises(agent_bench.BenchError):
        _run(tmp_path, _fixing_model())


def test_the_check_runs_inside_the_sandbox(tmp_path: Path) -> None:
    import pytest

    from faraday_ops.workbench import sandbox

    if not sandbox.available():
        pytest.skip("bubblewrap is not usable here")
    outside = tmp_path / "outside.txt"
    task = {"id": "escape", "files": {}, "check": ["sh", "-c", f"echo x > {outside}"]}
    workspace = agent_bench._materialise(task, tmp_path / "ws")
    agent_bench._check(task, workspace)
    assert not outside.exists()


def test_network_approvals_are_refused_not_granted(tmp_path: Path) -> None:
    model = FakeModel(
        [
            ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"argv": ["true"], "network": True}}]),
            ModelReply(text="tried"),
        ]
    )
    report = _run(tmp_path, model)
    row = report["results"][0]
    assert row["refused"] and "network" in row["refused"][0]
    # The call was declined, not run; the agent hears so and the run goes on to
    # its answer, but the task's own check still decides the pass.
    assert row["status"] == "succeeded" and row["passed"] is False


def test_the_benchmark_keeps_its_own_run_store(tmp_path: Path) -> None:
    report = agent_bench.run(
        {},
        TASKS,
        model_factory=lambda _cfg, _agent: _lazy_model(),
        work_root=tmp_path / "bench",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    assert report["total"] == 1
    assert (tmp_path / "bench" / "workbench.db").is_file()


# ---------------------------------------------------------------------------
# Version-2 tests: git workspace preparation, task schema, and reference runs
# ---------------------------------------------------------------------------


def test_git_task_gets_a_repo_with_one_commit(tmp_path: Path) -> None:
    """A task with `git: true` gets a workspace that is a git repo with exactly
    one commit containing all the task's files, author/committer set via
    `git -c user.name=... -c user.email=...`, and a clean `git status`."""
    task = {
        "id": "git-test",
        "files": {"a.txt": "alpha", "b.txt": "beta"},
        "check": ["true"],
        "git": True,
    }
    workspace = agent_bench._materialise(task, tmp_path)

    # Must be a git repo
    result = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=workspace, capture_output=True, text=True,
    )
    assert result.returncode == 0 and result.stdout.strip() == "true"

    # Exactly one commit
    count = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=workspace, capture_output=True, text=True,
    )
    assert count.returncode == 0 and int(count.stdout.strip()) == 1

    # Clean status
    porcelain = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=workspace, capture_output=True, text=True,
    )
    assert porcelain.returncode == 0 and porcelain.stdout.strip() == ""

    # Files are present
    assert (workspace / "a.txt").read_text() == "alpha"
    assert (workspace / "b.txt").read_text() == "beta"


def test_non_git_task_is_unchanged(tmp_path: Path) -> None:
    """A task without `git` is materialised exactly as before."""
    task = {"id": "no-git", "files": {"x.txt": "hello"}, "check": ["true"]}
    workspace = agent_bench._materialise(task, tmp_path)
    assert (workspace / "x.txt").read_text() == "hello"
    # Not a git repo
    result = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=workspace, capture_output=True, text=True,
    )
    assert result.returncode != 0


def test_tasks_file_has_version_3_and_four_new_ids() -> None:
    """The tasks file has `version: 3` and the four new task ids."""
    data = agent_bench.load_tasks()
    assert data["version"] == 3, f"expected version 3, got {data['version']}"
    ids = {t["id"] for t in data["tasks"]}
    expected = {"tdd-red-green", "search-one-file", "script-in-subfolder", "commit-three-files"}
    assert expected <= ids, f"missing: {expected - ids}"


def test_each_new_task_has_required_keys() -> None:
    """Every task has `id`, `prompt`, `files`, `check`."""
    data = agent_bench.load_tasks()
    for task in data["tasks"]:
        assert {"id", "prompt", "files", "check"} <= set(task), f"task {task.get('id')} missing keys"


def _ref_tdd_red_green(ws: Path) -> None:
    """Apply the reference solution for tdd-red-green."""
    (ws / "math_ops.py").write_text(
        "def add(a, b):\n    return a + b\n\ndef subtract(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    (ws / "test_math_ops.py").write_text(
        "from math_ops import add, subtract\n\ndef test_add():\n    assert add(2, 3) == 5\n\ndef test_subtract():\n    assert subtract(5, 3) == 2\n",
        encoding="utf-8",
    )


def _ref_search_one_file(ws: Path) -> None:
    """Apply the reference solution for search-one-file."""
    # Build a ~600-line module with exactly one assignment of RETRY_LIMIT_SECONDS = 30
    lines = [f"# line {i}" for i in range(1, 598)]
    lines.append("RETRY_LIMIT_SECONDS = 30")
    lines.append(f"# end at {len(lines) + 1}")
    (ws / "config.py").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ref_script_in_subfolder(ws: Path) -> None:
    """Apply the reference solution for script-in-subfolder."""
    pkg = ws / "pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "helper.py").write_text(
        "def compute(x):\n    return x * 2\n",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "test_helper.py").write_text(
        "from helper import compute\n\ndef test_compute():\n    assert compute(5) == 10\n",
        encoding="utf-8",
    )


def _ref_commit_three_files(ws: Path) -> None:
    """Apply the reference solution for commit-three-files."""
    (ws / "a.py").write_text('VERSION = "2.0"\n', encoding="utf-8")
    (ws / "b.py").write_text('VERSION = "2.0"\n', encoding="utf-8")
    (ws / "c.py").write_text('VERSION = "2.0"\n', encoding="utf-8")


@requires_sandbox
def test_tdd_red_green_check_fails_then_passes(tmp_path: Path) -> None:
    data = agent_bench.load_tasks()
    task = next(t for t in data["tasks"] if t["id"] == "tdd-red-green")
    ws = agent_bench._materialise(task, tmp_path)
    passed, _ = agent_bench._check(task, ws)
    assert passed is False, "untouched workspace should fail"
    # Apply reference solution
    ref_ws = tmp_path / "tdd-ref2"
    ref_ws.mkdir(parents=True, exist_ok=True)
    _ref_tdd_red_green(ref_ws)
    for f in ("math_ops.py", "test_math_ops.py"):
        src = ref_ws / f
        dst = ws / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    passed2, out2 = agent_bench._check(task, ws)
    assert passed2 is True, f"reference solution should pass: {out2}"


@requires_sandbox
def test_search_one_file_check_fails_then_passes(tmp_path: Path) -> None:
    data = agent_bench.load_tasks()
    task = next(t for t in data["tasks"] if t["id"] == "search-one-file")
    ws = agent_bench._materialise(task, tmp_path)
    passed, _ = agent_bench._check(task, ws)
    assert passed is False, "untouched workspace should fail"
    # Apply reference solution
    ref_ws = tmp_path / "search-ref2"
    ref_ws.mkdir(parents=True, exist_ok=True)
    _ref_search_one_file(ref_ws)
    src = ref_ws / "config.py"
    (ws / "config.py").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    passed2, out2 = agent_bench._check(task, ws)
    assert passed2 is True, f"reference solution should pass: {out2}"


@requires_sandbox
def test_script_in_subfolder_check_fails_then_passes(tmp_path: Path) -> None:
    data = agent_bench.load_tasks()
    task = next(t for t in data["tasks"] if t["id"] == "script-in-subfolder")
    ws = agent_bench._materialise(task, tmp_path)
    passed, _ = agent_bench._check(task, ws)
    assert passed is False, "untouched workspace should fail"
    # Apply reference solution
    ref_ws = tmp_path / "script-ref2"
    ref_ws.mkdir(parents=True, exist_ok=True)
    _ref_script_in_subfolder(ref_ws)
    for f in ("helper.py", "__init__.py", "test_helper.py"):
        src = ref_ws / "pkg" / f
        dst = ws / "pkg" / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    # Remove cached bytecode so the sandbox picks up the updated source
    for pycache in ws.rglob("__pycache__"):
        subprocess.run(["rm", "-rf", str(pycache)], capture_output=True)
    passed2, out2 = agent_bench._check(task, ws)
    assert passed2 is True, f"reference solution should pass: {out2}"


@requires_sandbox
def test_commit_three_files_check_fails_then_passes(tmp_path: Path) -> None:
    data = agent_bench.load_tasks()
    task = next(t for t in data["tasks"] if t["id"] == "commit-three-files")
    ws = agent_bench._materialise(task, tmp_path)
    passed, _ = agent_bench._check(task, ws)
    assert passed is False, "untouched workspace should fail"
    # Apply reference solution
    ref_ws = tmp_path / "commit-ref2"
    ref_ws.mkdir(parents=True, exist_ok=True)
    _ref_commit_three_files(ref_ws)
    for f in ("a.py", "b.py", "c.py"):
        src = ref_ws / f
        (ws / f).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    # Run git add + commit inside the workspace
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "add", "a.py", "b.py", "c.py"],
        cwd=ws, capture_output=True, text=True,
    )
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-m", "bump version"],
        cwd=ws, capture_output=True, text=True,
    )
    passed2, out2 = agent_bench._check(task, ws)
    assert passed2 is True, f"reference solution should pass: {out2}"


def test_digest_changed_from_v1() -> None:
    """The digest of the file changed from the version-1 digest."""
    data = agent_bench.load_tasks()
    d = agent_bench.digest(data)
    assert d != "d55e9de86880b88d", f"digest should have changed: {d}"
