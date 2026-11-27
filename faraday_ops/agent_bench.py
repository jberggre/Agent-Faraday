"""The agentic benchmark: a task is a workspace, a prompt and a check.

`benchmark.py` scores single-shot artifacts. This one scores the agent loop the
console and workbench actually use: each task copies a small project into a
fresh workspace, runs one workbench run on it with every approval granted (the
sandbox still bounds what a command can reach), then runs the task's check
command. Exit 0 is a pass. Steps, tokens and wall time are recorded per task.

Because the run grants approvals automatically, it refuses to start without a
usable bubblewrap sandbox, forces `workspace-write` for the run, runs each
check inside the same sandbox, and denies every call that asks for network.

The task file is versioned and its digest travels with every report, like the
frozen benchmark, so two reports compare only when they ran the same tasks.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from .workbench import driver

DEFAULT_TASKS = "config/agent_bench_tasks.yaml"


class BenchError(RuntimeError):
    """The benchmark refused to run; the message says why."""
TERMINAL = {"succeeded", "failed", "cancelled"}
CHECK_TIMEOUT_S = 120


def load_tasks(path: str | Path | None = None) -> dict[str, Any]:
    import yaml

    target = Path(path) if path else config_mod.REPO_ROOT / DEFAULT_TASKS
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise ValueError(f"{target} must hold a mapping with a tasks list")
    return data


def digest(tasks: dict[str, Any], only: list[str] | None = None) -> str:
    """Of the tasks that actually ran: a partial run must not look comparable."""
    chosen = tasks
    if only:
        chosen = {**tasks, "tasks": [t for t in tasks.get("tasks") or [] if t.get("id") in only]}
    return hashlib.sha256(json.dumps(chosen, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _materialise(task: dict[str, Any], root: Path) -> Path:
    workspace = root / str(task["id"])
    workspace.mkdir(parents=True, exist_ok=False)
    for relative, content in (task.get("files") or {}).items():
        target = (workspace / relative).resolve()
        if not target.is_relative_to(workspace.resolve()):
            raise ValueError(f"task {task['id']}: file {relative!r} escapes the workspace")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
    if task.get("git"):
        _init_git(workspace)
    return workspace


def _init_git(workspace: Path) -> None:
    """Initialise a git repo with one commit containing all task files."""
    subprocess.run(
        ["git", "init"],
        cwd=workspace, capture_output=True, text=True, check=True,
    )
    subprocess.run(
        ["git", "-c", "user.name=Benchmark", "-c", "user.email=bench@example.invalid",
         "add", "."],
        cwd=workspace, capture_output=True, text=True, check=True,
    )
    subprocess.run(
        ["git", "-c", "user.name=Benchmark", "-c", "user.email=bench@example.invalid",
         "commit", "-m", "benchmark task"],
        cwd=workspace, capture_output=True, text=True, check=True,
    )


def _check(task: dict[str, Any], workspace: Path) -> tuple[bool, str]:
    argv = task.get("check")
    if not isinstance(argv, list) or not argv:
        return False, "task has no check command"
    from .workbench import sandbox as sandbox_mod

    # The check imports model-written code; it runs in the same sandbox.
    wrapped = sandbox_mod.wrap([str(part) for part in argv], workspace, "workspace-write")
    try:
        done = subprocess.run(
            wrapped,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_S,
            check=False,
            # The same interpreter the agent's test_run uses, so a pytest task
            # is graded by an environment that has pytest.
            env={**os.environ, "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"check failed to run: {exc}"
    return done.returncode == 0, (done.stdout + done.stderr)[-2000:]


def run(
    cfg: dict[str, Any],
    tasks: dict[str, Any] | None = None,
    *,
    work_root: Path,
    model_factory: Callable[[dict[str, Any], str], Any] | None = None,
    only: list[str] | None = None,
    timeout_s: float = 1800.0,
    **runtime_kwargs: Any,
) -> dict[str, Any]:
    """Run every task (or `only` these ids) and return the report."""
    from .workbench.events import EventBus
    from .workbench.runtime import AgentRuntime, RunRequest
    from .workbench.store import WorkbenchStore

    from .workbench import sandbox as sandbox_mod

    if not sandbox_mod.available():
        raise BenchError(
            "the agentic benchmark approves model-written commands automatically; "
            "it needs a usable bubblewrap sandbox and will not run without one"
        )
    cfg = {**cfg, "workbench": {**(cfg.get("workbench") or {})}}
    cfg["workbench"]["runtime"] = {**(cfg["workbench"].get("runtime") or {}), "sandbox": "workspace-write"}
    tasks = tasks or load_tasks()
    work_root.mkdir(parents=True, exist_ok=True)
    # Benchmark runs keep their own store, out of the owner's run history.
    store_path = runtime_kwargs.pop("store_path", None) or work_root / "workbench.db"
    results: list[dict[str, Any]] = []
    for task in tasks["tasks"]:
        if only and task["id"] not in only:
            continue
        workspace = _materialise(task, work_root)
        store = WorkbenchStore(store_path)
        runtime = AgentRuntime(
            cfg,
            store=store,
            bus=EventBus(store),
            model_factory=model_factory,
            **runtime_kwargs,
        )
        started_at = time.monotonic()
        started = runtime.start(RunRequest(str(task["prompt"]), str(workspace), agent=str(task.get("agent") or "builder")))
        refused: list[str] = []
        payload = driver.drive(
            runtime, started["run_id"], timeout_s=timeout_s, approve="sandboxed", refused=refused
        )
        seconds = round(time.monotonic() - started_at, 2)
        passed, output = _check(task, workspace)
        terminal = next(
            (e for e in reversed(payload.get("events") or []) if e["kind"] in ("run.done", "run.failed", "run.cancelled")),
            {"data": {}},
        )
        tokens = dict(terminal["data"].get("usage") or {"prompt": 0, "completion": 0})
        calls = sum(1 for event in payload.get("events") or [] if event["kind"] == "run.tool")
        results.append(
            {
                "id": task["id"],
                "passed": passed,
                "status": payload["run"]["status"],
                "reason": payload["run"].get("reason", ""),
                "steps": int(terminal["data"].get("steps") or 0),
                "tool_calls": calls,
                "seconds": seconds,
                "tokens": tokens,
                "check_output": output,
                "refused": refused,
            }
        )
    passed = sum(1 for row in results if row["passed"])
    return {
        "at": datetime.now(UTC).isoformat(),
        "version": tasks.get("version"),
        "digest": digest(tasks, only),
        "pass_rate": round(passed / len(results), 3) if results else 0.0,
        "passed": passed,
        "total": len(results),
        "results": results,
    }

