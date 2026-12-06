"""Run a plan file task by task through the headless run."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Task:
    ident: str
    title: str
    body: str


@dataclass(frozen=True)
class Result:
    ident: str
    title: str
    status: str
    tries: int
    commit: str
    note: str
    dismiss_failed: str = ""


_TASK = re.compile(r"^(?:##\s+(?P<ident>[A-Z]\d+)\. (?P<title>.+)|###\s+Task\s+(?P<num>\d+):\s+(?P<title2>.+))$")
_HEADING = re.compile(r"^#{1,6}\s")


def parse_plan(text: str) -> list[Task]:
    tasks: list[Task] = []
    current: Task | None = None
    body_lines: list[str] = []

    for line in text.splitlines():
        if _TASK.match(line):
            if current is not None:
                tasks.append(Task(ident=current.ident, title=current.title, body="\n".join(body_lines).strip()))
                body_lines.clear()
            m = _TASK.match(line)
            ident = m.group("ident") or m.group("num")
            title = (m.group("title") or m.group("title2")).strip()
            current = Task(ident=ident, title=title, body="")
        elif _HEADING.match(line):
            if current is not None:
                tasks.append(Task(ident=current.ident, title=current.title, body="\n".join(body_lines).strip()))
                body_lines.clear()
                current = None
        else:
            if current is not None:
                body_lines.append(line)

    if current is not None:
        tasks.append(Task(ident=current.ident, title=current.title, body="\n".join(body_lines).strip()))

    return tasks


def _done(results_path: Path) -> set[str]:
    """Return the set of idents that already have a line starting '- IDENT ' and containing ': ok after'."""
    if not results_path.exists():
        return set()
    done: set[str] = set()
    for line in results_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("- ") and ": ok after" in stripped:
            parts = stripped[2:].split(None, 1)
            if parts:
                done.add(parts[0])
    return done


def _append(results_path: Path, line: str) -> None:
    """Append line + newline to the file (create it if missing, utf-8)."""
    if results_path.exists():
        results_path.write_text(
            results_path.read_text(encoding="utf-8") + line + "\n",
            encoding="utf-8",
        )
    else:
        results_path.write_text(line + "\n", encoding="utf-8")


def _stop_found(plan: Path, workspace: Path) -> bool:
    """Return True when a file named STOP exists in workspace or in plan.parent."""
    return (workspace / "STOP").exists() or (plan.parent / "STOP").exists()


def run_plan(
    plan: str | Path,
    workspace: str | Path,
    *,
    until: str = "",
    tries: int = 3,
    runner: Callable[[str, Path, str], int],
    commit: Callable[[Path, str], str] | None = None,
    use_worktrees: bool = False,
    verify: Callable[[Path], tuple[bool, str]] | None = None,
    cfg: dict[str, Any] | None = None,
    owner_approved: bool = False,
    worktrees_root: Path | None = None,
) -> list[Result]:
    plan = Path(plan)
    workspace = Path(workspace)
    if not plan.is_file():
        raise FileNotFoundError(f"plan file not found: {plan}")
    results_path = plan.parent / "PLAN-RESULTS.md"
    tasks = parse_plan(plan.read_text(encoding="utf-8"))
    done = _done(results_path)
    results: list[Result] = []

    for task in tasks:
        ident = task.ident
        title = task.title

        # (a) skip already-done tasks
        if ident in done:
            results.append(Result(ident=ident, title=title, status="ok", tries=0, commit="", note="already done"))
            continue

        # (b) check for STOP file before running
        if _stop_found(plan, workspace):
            line = f"- {ident} {title}: stopped, STOP file found"
            _append(results_path, line)
            results.append(Result(ident=ident, title=title, status="stopped", tries=0, commit="", note=line))
            return results

        # Check autopilot cap before running
        if cfg is not None:
            from .plan_workers import can_start_worker_run
            ok, reason = can_start_worker_run(cfg, owner_approved=owner_approved)
            if not ok:
                line = f"- {ident} {title}: stopped, {reason}"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="stopped", tries=0, commit="", note=line))
                return results

        # Build prompt
        body_lines = task.body.split("\n") if task.body else []
        prompt_lines = [title, ""] + body_lines + [""]
        prompt_lines.append(f"This is plan task {ident}. Make the change, run its checks, and say what you ran.")
        prompt = "\n".join(prompt_lines)

        # Determine workspace to use (worktree or original)
        run_workspace = workspace
        worker = None
        baseline: set[str] | None = None
        if use_worktrees:
            from .plan_workers import create_worker_worktree
            worker = create_worker_worktree(workspace, ident, worktrees_root=worktrees_root)
            run_workspace = worker.path
        elif (workspace / ".git").exists():
            from .plan_workers import snapshot_dirty_paths
            baseline = snapshot_dirty_paths(workspace)

        # Loop attempts
        last_code = 0
        for attempt in range(1, tries + 1):
            if attempt > 1 and _stop_found(plan, workspace):
                line = f"- {ident} {title}: stopped, STOP file found"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="stopped", tries=attempt, commit="", note=line))
                return results

            if attempt > 1:
                prompt += f"\nAn earlier try ended with exit code {last_code}; look at what is already done before changing anything."

            code = runner(prompt, run_workspace, until)
            last_code = code

            if code == 0:
                break
            if code == 2:
                line = f"- {ident} {title}: stopped, approval it cannot give (exit 2)"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="stopped", tries=attempt, commit="", note=line))
                return results

        # (d) all retries exhausted
        if code != 0:
            line = f"- {ident} {title}: failed after {tries} tries (last exit {code})"
            _append(results_path, line)
            results.append(Result(ident=ident, title=title, status="failed", tries=tries, commit="", note=line))
            return results

        # (e) success - commit only this step's changes
        if worker is not None:
            if cfg is not None:
                from .plan_workers import record_worker_run
                record_worker_run(cfg, ident=ident)
            from .plan_workers import boss_merge_worker, scoped_git_commit
            sha = scoped_git_commit(run_workspace, title)
            merge_res = boss_merge_worker(workspace, worker, verify=verify, cfg=cfg)
            if not merge_res.merged:
                status = "conflict" if merge_res.conflict else "failed"
                line = f"- {ident} {title}: {status}, {merge_res.reason}: {merge_res.detail}"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status=status, tries=attempt, commit=sha, note=line))
                return results
            sha = merge_res.commit or sha
        else:
            commit_fn = commit or git_commit
            if baseline is not None and commit_fn is git_commit:
                sha = git_commit(run_workspace, title, baseline_status=baseline)
            else:
                sha = commit_fn(run_workspace, title)

        n_str = "1 try" if attempt == 1 else f"{attempt} tries"
        # G10 — dismiss the worktree now that it is merged (with Trash guard).
        dismiss_failed = ""
        if worker is not None:
            from .plan_workers import dismiss_worker_worktree
            try:
                dismiss_worker_worktree(workspace, worker, cfg=cfg)
            except Exception as exc:  # noqa: BLE001
                # If dismissal fails (e.g. unexpected state), log but don't break the plan.
                dismiss_failed = f"worktree dismiss failed: {exc}"
            else:
                n_str = f"{n_str} + dismissed"
        if sha:
            line = f"- {ident} {title}: ok after {n_str}, commit {sha}"
        else:
            line = f"- {ident} {title}: ok after {n_str}, no changes"
        if dismiss_failed:
            line += f"; {dismiss_failed}"
        _append(results_path, line)
        results.append(Result(ident=ident, title=title, status="ok", tries=attempt, commit=sha, note=line, dismiss_failed=dismiss_failed))

    return results


def git_commit(
    workspace: Path,
    title: str,
    *,
    paths: Sequence[str] | None = None,
    baseline_status: set[str] | None = None,
) -> str:
    """Stage only the relevant files and commit with title; returns short commit id or empty string when nothing changed."""
    workspace = Path(workspace)

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(workspace), *args],
            capture_output=True,
            text=True,
            timeout=120,
        )

    # Determine which paths to stage (delegated to plan_workers)
    if paths is not None:
        staged: list[str] = []
        for p in paths:
            staged.append(p)
    elif baseline_status is not None:
        from .plan_workers import snapshot_dirty_paths
        current = snapshot_dirty_paths(workspace)
        touched = sorted(current - baseline_status)
        if not touched:
            return ""
        staged = touched
    else:
        staged = []

    # Stage the selected paths (must be first subprocess call so monkeypatch works)
    added = git("add", "--", *staged) if staged else git("add", "-A")
    if added.returncode != 0:
        raise RuntimeError("git add failed: " + (added.stderr or added.stdout).strip())
    if git("diff", "--cached", "--quiet").returncode == 0:
        return ""
    done = git("commit", "-q", "-m", title)
    if done.returncode != 0:
        raise RuntimeError("git commit failed: " + (done.stderr or done.stdout).strip())
    return git("rev-parse", "--short", "HEAD").stdout.strip()


def headless_runner(cfg: dict) -> Callable[[str, Path, str], int]:
    """Return a runner that calls headless.run_headless."""

    def run(prompt: str, workspace: Path, until: str) -> int:
        from . import headless

        return headless.run_headless(
            cfg, prompt, str(workspace), approve="sandboxed", fmt="text", until=until
        )

    return run

