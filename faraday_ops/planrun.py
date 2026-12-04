"""Run a plan file task by task through the headless run."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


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
    commit: Callable[[Path, str], str],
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

        # Build prompt
        body_lines = task.body.split("\n") if task.body else []
        prompt_lines = [title, ""] + body_lines + [""]
        prompt_lines.append(f"This is plan task {ident}. Make the change, run its checks, and say what you ran.")
        prompt = "\n".join(prompt_lines)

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

            code = runner(prompt, workspace, until)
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

        # (e) success
        sha = commit(workspace, title)
        if attempt == 1:
            n_str = "1 try"
        else:
            n_str = f"{attempt} tries"
        if sha:
            line = f"- {ident} {title}: ok after {n_str}, commit {sha}"
        else:
            line = f"- {ident} {title}: ok after {n_str}, no changes"
        _append(results_path, line)
        results.append(Result(ident=ident, title=title, status="ok", tries=attempt, commit=sha, note=line))

    return results


def git_commit(workspace: Path, title: str) -> str:
    """Stage everything and commit with title; returns short commit id or empty string when nothing changed."""
    # Plain git on purpose so the repository's own commit hooks run.
    workspace = Path(workspace)

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(workspace), *args],
            capture_output=True,
            text=True,
            timeout=120,
        )

    added = git("add", "-A")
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

