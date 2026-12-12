"""Run a plan file task by task through the headless run."""
from __future__ import annotations

import contextlib
import io
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import plan_retry
from .plan_parse import Task, commit_message, parse_intro, parse_plan

__all__ = ["Task", "Result", "parse_plan", "parse_intro", "commit_message", "run_plan", "git_commit", "headless_runner"]


@dataclass(frozen=True)
class Result:
    ident: str
    title: str
    status: str
    tries: int
    commit: str
    note: str
    dismiss_failed: str = ""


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
    gates: Callable[[Path, str, str], list] | None = None,
    precheck: Callable[[str, Path], int] | None = None,
    check: Callable[[str, Path], tuple[int, str]] | None = None,
) -> list[Result]:
    plan = Path(plan)
    workspace = Path(workspace)
    if not plan.is_file():
        raise FileNotFoundError(f"plan file not found: {plan}")
    results_path = plan.parent / "PLAN-RESULTS.md"
    plan_text = plan.read_text(encoding="utf-8")
    tasks = parse_plan(plan_text)
    intro = parse_intro(plan_text)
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

        # Build prompt: the plan's intro (rules before the first step) leads every step.
        body_lines = task.body.split("\n") if task.body else []
        prompt_lines = [title, ""] + body_lines + [""]
        prompt_lines.append(f"This is plan task {ident}. Make the change, run its checks, and say what you ran.")
        base_prompt = "\n".join(prompt_lines)
        if intro:
            base_prompt = intro + "\n\n" + base_prompt
        prompt = base_prompt
        # A step with its own "Until:" line uses it; other steps use the global until.
        step_until = task.until or until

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

        # Record base sha before the first try
        base = ""
        if (workspace / ".git").exists():
            base = plan_retry.head_full(workspace)

        # Handle until_file: resolve path, check existence, write copy, ensure gitignore
        check_file_path: Path | None = None
        check_file_copy: Path | None = None
        check_text: str | None = None
        if task.until_file:
            # Resolve the path against the plan file's folder; absolute paths are used as-is.
            check_file_path = Path(task.until_file)
            if not check_file_path.is_absolute():
                check_file_path = plan.parent / check_file_path
            if not check_file_path.exists():
                line = f"- {ident} {title}: stopped, check file not found: {check_file_path}"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="stopped", tries=0, commit="", note=line))
                continue
            check_text = check_file_path.read_text(encoding="utf-8")
            check_file_copy = _place_check(run_workspace, ident, check_text)
            if Path(workspace) != Path(run_workspace):
                _place_check(Path(workspace), ident, check_text)  # the precheck runs in the main workspace
            # The step's check is then the command "bash .faraday/checks/<id>.sh".
            step_until = f"bash .faraday/checks/{ident}.sh"

        # Precheck: if the step's check already passes, skip the runner
        if precheck is not None:
            precheck_code = precheck(step_until, workspace)
            if precheck_code == 0:
                line = f"- {ident} {title}: already passes, nothing to do"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="ok", tries=0, commit="", note=line))
                continue

        # Loop attempts
        last_code = 0
        gate_failures: list = []
        check_output = ""
        model_committed = False
        run_exit: int | None = None
        for attempt in range(1, tries + 1):
            if attempt > 1 and _stop_found(plan, workspace):
                line = f"- {ident} {title}: stopped, STOP file found"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="stopped", tries=attempt, commit="", note=line))
                return results

            if attempt > 1:
                changed = plan_retry.changed_files(run_workspace)
                prompt = base_prompt + plan_retry.retry_note(last_code, check_output, changed, gate_failures)

            if check_text is not None:
                _place_check(run_workspace, ident, check_text)  # every try runs the real check, not an edited copy
            code = runner(prompt, run_workspace, step_until)
            last_code = code
            run_exit = None  # set only when this try's failed run is rescued by its check

            # Undo any commit the model made itself so only checked work is committed.
            if plan_retry.undo_commits(run_workspace, base):
                model_committed = True

            if code == 2:
                reason = getattr(runner, "last_reason", "").strip()
                if reason:
                    line = f"- {ident} {title}: stopped (exit 2): {reason}"
                else:
                    line = f"- {ident} {title}: stopped, approval it cannot give (exit 2)"
                _append(results_path, line)
                results.append(Result(ident=ident, title=title, status="stopped", tries=attempt, commit="", note=line))
                return results

            # After a failed try (code != 0 and != 2), run the check once and capture its output.
            if code != 0 and check is not None and step_until:
                # A run that exited 0 already passed the check; only a failed run is checked here.
                check_code, check_output = check(step_until, run_workspace)
                if check_code == 0:
                    # The check passed even though the runner exited non-zero: rescue the try.
                    run_exit = code
                    code = 0
                else:
                    # Check failed: keep the output for the retry note and continue to the next try.
                    continue
            elif code != 0:
                check_output = ""

            if code == 0:
                # After a try whose runner returned 0 (or was rescued by a passing check), and before the gates, compare the copy with the original file.
                if check_file_copy is not None and check_text is not None:
                    if check_file_copy.read_text(encoding="utf-8") != check_text:
                        # The try fails exactly like a failed gate.
                        from .plan_gates import GateResult
                        gate_failures.append(GateResult(
                            name="check-file",
                            ok=False,
                            outcome="changed",
                            detail=f"the check file .faraday/checks/{ident}.sh was changed during the run",
                        ))
                        code = 1  # treat as failed try
                        check_output = ""  # gates failed, not the check
                        continue
                # Run gates after successful runner
                if gates is not None:
                    gate_results = gates(run_workspace, base, task.body)
                    failed_gates = [g for g in gate_results if not g.ok]
                    if failed_gates:
                        gate_failures = failed_gates
                        code = 1  # treat as failed try
                        check_output = ""  # gates failed, not the check
                        continue
                break

        # (d) all retries exhausted
        if code != 0:
            if gate_failures:
                gate_names = ", ".join(f"{g.name}={g.outcome}" for g in gate_failures)
                line = f"- {ident} {title}: failed after {tries} tries (gates: {gate_names})"
            else:
                line = f"- {ident} {title}: failed after {tries} tries (last exit {code})"
            # Set aside the failed step's edits so they don't contaminate the next step.
            if baseline is not None:
                from .plan_workers import set_aside
                stash_msg = set_aside(workspace, ident, baseline)
                if stash_msg:
                    line += f'; leftovers set aside in git stash "{stash_msg}"'
            _append(results_path, line)
            results.append(Result(ident=ident, title=title, status="failed", tries=tries, commit="", note=line))
            return results

        # (e) success - commit only this step's changes
        message = commit_message(task)
        if worker is not None:
            if cfg is not None:
                from .plan_workers import record_worker_run
                record_worker_run(cfg, ident=ident)
            from .plan_workers import boss_merge_worker, scoped_git_commit
            sha = scoped_git_commit(run_workspace, message)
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
                sha = git_commit(run_workspace, message, baseline_status=baseline)
            else:
                sha = commit_fn(run_workspace, message)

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
            if model_committed:
                line = f"- {ident} {title}: ok after {n_str}, commit {sha} (committed during the run)"
            else:
                line = f"- {ident} {title}: ok after {n_str}, commit {sha}"
        else:
            moved = plan_retry.head_moved(run_workspace, base)
            if moved:
                line = f"- {ident} {title}: ok after {n_str}, commit {moved} (committed during the run)"
            else:
                line = f"- {ident} {title}: ok after {n_str}, no changes"
        if gates is not None:
            from . import plan_gates
            line += "; " + plan_gates.summarize(gate_results)
        if run_exit is not None:
            line += f"; the run ended with exit {run_exit} but the check and gates passed"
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
    if staged:
        done = git("commit", "-q", "-m", title, "--", *staged)
    else:
        done = git("commit", "-q", "-m", title)
    if done.returncode != 0:
        raise RuntimeError("git commit failed: " + (done.stderr or done.stdout).strip())
    return git("rev-parse", "--short", "HEAD").stdout.strip()


def _place_check(folder: Path, ident: str, text: str) -> Path:
    """Write a step's check to <folder>/.faraday/checks/<ident>.sh, kept out of git's changes."""
    copy = folder / ".faraday" / "checks" / f"{ident}.sh"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text(text, encoding="utf-8")
    if (folder / ".git").exists():
        ignored = subprocess.run(["git", "-C", str(folder), "check-ignore", "-q", str(copy)], capture_output=True, check=False)
        if ignored.returncode != 0:
            found = subprocess.run(
                ["git", "-C", str(folder), "rev-parse", "--git-path", "info/exclude"],
                capture_output=True, text=True, check=True,
            )
            exclude = Path(found.stdout.strip())
            if not exclude.is_absolute():
                exclude = folder / exclude
            exclude.parent.mkdir(parents=True, exist_ok=True)
            before = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
            exclude.write_text(before + ("\n" if before and not before.endswith("\n") else "") + ".faraday/\n", encoding="utf-8")
    return copy


class _Tee(io.TextIOBase):
    """Pass stderr text straight on, and remember the last "[faraday] " line."""

    def __init__(self, real) -> None:
        self._real = real
        self._partial = ""
        self.last = ""

    def write(self, text: str) -> int:
        self._real.write(text)
        self._partial += text
        *lines, self._partial = self._partial.split("\n")
        for line in lines:
            if line.startswith("[faraday] "):
                self.last = line[len("[faraday] "):]
        return len(text)

    def flush(self) -> None:
        self._real.flush()


class _HeadlessRunner:
    """Callable wrapper around headless.run_headless that remembers the last [faraday] reason."""

    def __init__(self, cfg: dict) -> None:
        self._cfg = cfg
        self.last_reason: str = ""

    def __call__(self, prompt: str, workspace: Path, until: str) -> int:
        from . import headless

        self.last_reason = ""
        tee = _Tee(sys.stderr)
        try:
            with contextlib.redirect_stderr(tee):
                return headless.run_headless(
                    self._cfg, prompt, str(workspace), approve="sandboxed", fmt="text", until=until
                )
        finally:
            self.last_reason = tee.last


def headless_runner(cfg: dict) -> _HeadlessRunner:
    """Return a runner that calls headless.run_headless and remembers the last [faraday] reason."""
    return _HeadlessRunner(cfg)

