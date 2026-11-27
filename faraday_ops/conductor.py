"""Conduct Freebuff through a bounded self-improvement mission.

Freebuff CLI 0.2.36 has no ``/mission`` command. Faraday therefore owns the
mission loop: it measures gaps, starts a dedicated worktree, sends Freebuff one
bounded implementation turn, inspects the result, runs rails and acceptance,
then re-scans and sends an adapted next prompt.

Nothing here commits, merges, pushes or touches ``main``. Qualified changes are
left staged in the mission worktree, with a report under the data directory, so
the owner can review the diff and decide whether to commit.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import gaps as gaps_mod
from . import journal as journal_mod
from . import offload as offload_mod
from . import rails

Runner = Callable[[str, Path, float], dict[str, Any]]
MAX_BRIEF_CHARS = 8000
DEFAULT_CHECKIN_S = 420.0
DEFAULT_MAX_TURNS = 4
DEFAULT_ACCEPT_TIMEOUT_S = 900.0
STOP_FILES = ("MISSION_STOP", "NIGHTSHIFT_STOP", "STOP")


class ConductorError(RuntimeError):
    """A mission cannot start or its worktree is unsafe."""


def settings(cfg: dict[str, Any]) -> dict[str, Any]:
    node = config_mod.get(cfg, "self_build", "mission", default={}) or {}
    if not isinstance(node, dict):
        raise ConductorError("self_build.mission must be a mapping")
    try:
        return {
            "provider": str(node.get("provider") or "freebuff"),
            "checkin_s": max(60.0, float(node.get("checkin_s", DEFAULT_CHECKIN_S))),
            "max_turns": max(1, int(node.get("max_turns", DEFAULT_MAX_TURNS))),
            "max_minutes": max(1.0, float(node.get("max_minutes", 90))),
            "accept_timeout_s": max(
                1.0, float(node.get("accept_timeout_s", DEFAULT_ACCEPT_TIMEOUT_S))
            ),
            "branch_prefix": str(
                config_mod.get(cfg, "self_build", "branch_prefix", default="self-build")
                or "self-build"
            ).strip("/"),
            "worktrees": str(
                config_mod.get(cfg, "self_build", "worktrees", default=".worktrees")
                or ".worktrees"
            ),
        }
    except (TypeError, ValueError) as exc:
        raise ConductorError(f"self_build.mission has a non-numeric value: {exc}") from exc


def _git(root: Path, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _git_ok(root: Path, *args: str) -> bool:
    return _git(root, *args).returncode == 0


def available(cfg: dict[str, Any], provider_name: str = "freebuff") -> tuple[bool, str]:
    """Whether this process can plausibly drive the configured provider."""
    if os.name == "nt":
        return False, "Freebuff TUI conduction needs a POSIX pty; run it on the Linux hub"
    try:
        provider = offload_mod.providers(cfg).get(provider_name)
    except offload_mod.OffloadError as exc:
        return False, str(exc)
    if provider is None:
        return False, f"offload provider {provider_name!r} is not configured"
    if provider.mode not in ("tty", "batch"):
        return False, f"offload provider {provider_name!r} must use mode: tty or batch"
    if provider.mode == "tty" and os.name == "nt":
        return False, "that TUI needs a POSIX pty; run it on the Linux hub"
    if shutil.which(provider.binary) is None:
        return False, f"{provider.binary} is not installed or not on PATH"
    return True, ""


def _ensure_worktree(root: Path, branch: str, worktree: Path, base_ref: str | None) -> Path:
    if not _git_ok(root, "rev-parse", "--git-dir"):
        raise ConductorError(f"{root} is not a git checkout")
    if worktree.exists():
        if not _git_ok(worktree, "rev-parse", "--is-inside-work-tree"):
            raise ConductorError(f"{worktree} exists but is not a git worktree")
        current = _git(worktree, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if current != branch:
            raise ConductorError(
                f"{worktree} is on {current or 'a detached HEAD'}, not {branch}; refusing to reuse it"
            )
        return worktree
    worktree.parent.mkdir(parents=True, exist_ok=True)
    branch_exists = _git_ok(root, "rev-parse", "--verify", branch)
    args = ["worktree", "add", str(worktree)]
    args += [branch] if branch_exists else ["-b", branch, base_ref or "HEAD"]
    result = _git(root, *args)
    if result.returncode != 0:
        raise ConductorError(
            f"could not create mission worktree {worktree}: "
            f"{(result.stderr or result.stdout).strip()}"
        )
    return worktree


def _build_candidates(scan_payload: dict[str, Any], limit: int = 6) -> list[dict[str, Any]]:
    chosen: list[dict[str, Any]] = []
    for item in scan_payload.get("candidates") or []:
        if not isinstance(item, dict) or item.get("class") != "build":
            continue
        files = [str(path) for path in item.get("files") or []]
        if not files or rails.plan_paths_violations(files):
            continue
        if not item.get("acceptance"):
            continue
        chosen.append(item)
    chosen.sort(key=lambda item: (-float(item.get("score") or 0), str(item.get("id") or "")))
    return chosen[: max(1, limit)]


def _candidate_lines(candidates: Sequence[dict[str, Any]]) -> str:
    if not candidates:
        return "- (the deterministic scan found no actionable build candidate)"
    return "\n".join(
        f"- `{item['id']}` (score {item.get('score', '?')}): {item.get('title', '')}. "
        f"Evidence: {str(item.get('evidence', ''))[:240]}"
        for item in candidates
    )


def read_brief(path: str | Path, root: str | Path) -> str:
    """Load the owner's mission brief from inside the repository.

    Without this the conductor can only ask Freebuff to pick a small fix from the
    scan, so a written brief for a multi-stage feature would be ignored. The brief
    is the owner's voice and it outranks the scan.
    """
    target = Path(path).expanduser().resolve()
    base = Path(root).resolve()
    if target != base and base not in target.parents:
        raise ConductorError(f"brief {target} is outside {base}")
    if target.is_dir():
        raise ConductorError(f"brief {target} is a directory, not a file")
    try:
        text = target.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConductorError(f"cannot read brief {target}: {exc}") from exc
    if not text:
        raise ConductorError(f"brief {target} is empty")
    if len(text) > MAX_BRIEF_CHARS:
        raise ConductorError(
            f"brief {target} is {len(text)} characters; the limit is {MAX_BRIEF_CHARS}. "
            "A brief that does not fit in a turn does not fit in a mission."
        )
    return text


def build_turn_prompt(
    *,
    worktree: Path,
    branch: str,
    candidates: Sequence[dict[str, Any]],
    turn: int,
    max_turns: int,
    last: dict[str, Any] | None,
    brief: str | None = None,
    provider: str = "freebuff",
) -> str:
    """The one-turn brief Faraday hands to the implementation provider."""
    if brief:
        brief_block = (
            "## The owner's brief\n\n"
            "This outranks the candidate list below: implement the brief. The scan is\n"
            "evidence for why the brief matters, not a menu to choose from.\n\n"
            f"{brief.strip()}\n\n"
        )
        candidate_intro = (
            "Context from Faraday's deterministic scan. Use it to judge the brief; do "
            "not substitute a different task for the brief."
        )
    else:
        brief_block = ""
        candidate_intro = (
            "These came from Faraday's deterministic scan. Inspect them and choose the "
            "most beneficial change that fits this turn. If the evidence points to a "
            "better small fix in the same area, say why and use it instead."
        )
    previous = "This is the first turn." if last is None else (
        f"Previous turn: {last.get('reason', '')}\n"
        f"Changed files: {', '.join(last.get('changed') or []) or 'none'}\n"
        f"Acceptance: {last.get('acceptance_reason', '')}\n"
        f"Previous output tail:\n{str(last.get('output') or '')[-1800:]}"
    )
    return f"""You are {provider}, the implementation tool. Faraday is the conductor.

## Mission

Improve this checkout with one coherent, small, reviewable change this turn.
Faraday is re-running the deterministic gap scan between turns and will send the
next adapted prompt after testing your work. There is no /mission command: do not
look for or invoke one. Work only in this turn.

Repository worktree: {worktree}
Mission branch: {branch} (not main)
Turn: {turn} of {max_turns}

{brief_block}## Measured improvement candidates

{candidate_intro}

{_candidate_lines(candidates)}

## Previous turn

{previous}

## Rules

- Do not edit frozen paths: faraday_ops/offload.py, rails.py, self_build.py,
  worker.py, notify.py, mcp_servers/verifier_gate.py, config/, deploy/,
  .githooks/, .github/, bootstrap.sh, SOUL.md, AGENTS.md, requirements*.txt.
- Do not commit, merge, push, deploy, install, use sudo, or touch main.
- Do not answer permission prompts or widen your permissions.
- Make one coherent change; keep it within 8 files and 400 changed lines.
- Add or update tests when the change warrants it. Run the narrowest relevant
  tests you can; Faraday will run the full acceptance suite afterward.
- If you are blocked, print a line beginning `BLOCKED:` with the exact reason.
- Finish with a short summary: files changed, tests run, what remains for the
  next turn. Faraday will inspect and decide the next prompt.
"""


def _stage_changes(worktree: Path) -> tuple[bool, str, str, str]:
    _git(worktree, "add", "-A")
    porcelain = _git(worktree, "status", "--porcelain").stdout
    patch = _git(worktree, "diff", "--cached", "--binary").stdout
    numstat = _git(worktree, "diff", "--cached", "--numstat").stdout
    return bool(porcelain.strip()), patch, numstat, porcelain


def _acceptance_commands() -> list[list[str]]:
    return [
        [sys.executable, "-m", "ruff", "check", "faraday_ops", "tests", "daemons", "mcp_servers"],
        [sys.executable, "-m", "pytest", "-q", "tests"],
        [sys.executable, "-m", "faraday_ops", "agents", "--lint"],
    ]


def _run_acceptance(
    worktree: Path,
    commands: Sequence[Sequence[str]],
    *,
    timeout_s: float,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    keep = {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "USER",
        "SHELL",
        "XDG_RUNTIME_DIR",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
    }
    env = {name: value for name, value in os.environ.items() if name in keep}
    env["FARADAY_DATA_DIR"] = str(worktree / ".faraday" / "data")
    for command in commands:
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                list(command),
                cwd=worktree,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                stdin=subprocess.DEVNULL,
                start_new_session=os.name != "nt",
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append(
                {
                    "command": " ".join(command),
                    "exit": None,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                    "error": str(exc),
                    "output": "",
                }
            )
            return {"ok": False, "reason": f"{command[0]} did not complete: {exc}", "commands": results}
        output = ((completed.stdout or "") + (completed.stderr or "")).strip()
        results.append(
            {
                "command": " ".join(command),
                "exit": completed.returncode,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "error": "",
                "output": output[-3000:],
            }
        )
        if completed.returncode != 0:
            return {
                "ok": False,
                "reason": f"acceptance failed: {' '.join(command)} exited {completed.returncode}",
                "commands": results,
            }
    return {"ok": True, "reason": "all acceptance commands exited 0", "commands": results}


def _journal(cfg: dict[str, Any], record: dict[str, Any]) -> None:
    path = config_mod.data_dir(cfg) / "logs" / "conductor.jsonl"
    payload = {"at": datetime.now(UTC).isoformat(), **record}
    journal_mod.append_line(path, json.dumps(payload, sort_keys=True) + "\n")


def _report(
    *,
    cfg: dict[str, Any],
    branch: str,
    worktree: Path,
    started: datetime,
    turns: Sequence[dict[str, Any]],
    stop_reason: str | None,
    candidates: Sequence[dict[str, Any]],
    staged: bool,
) -> Path:
    lines = [
        f"# Freebuff mission — {started.date().isoformat()}",
        "",
        "Freebuff is the implementation tool; Faraday conducted the turns, tests and review.",
        "",
        f"- Branch: `{branch}` (not `main`)",
        f"- Worktree: `{worktree}`",
        f"- Started: {started.isoformat()}",
        f"- Stop reason: {stop_reason or 'turn budget reached'}",
        "",
        "## What happened",
        "",
        "| turn | provider | changes | acceptance | note |",
        "|---|---|---|---|---|",
    ]
    for row in turns:
        lines.append(
            f"| {row['turn']} | {row['provider']} | "
            f"{', '.join(row.get('changed') or []) or 'none'} | "
            f"{row.get('acceptance_reason', '')} | {row.get('reason', '')} |"
        )
    if staged:
        decision = "The mission worktree contains staged changes but **no commit was made**."
        review = f"Review `git -C {worktree} diff --cached`, then commit, merge or discard it."
    else:
        decision = "The mission worktree contains no staged changes. **No commit was made**."
        review = "There is no staged diff to review; authenticate the provider and rerun the mission."
    lines += [
        "",
        "## Improvements considered",
        "",
        _candidate_lines(candidates),
        "",
        "## Owner decision",
        "",
        decision,
        review,
        "Nothing was pushed, merged into `main`, or deployed.",
        "",
    ]
    path = config_mod.data_dir(cfg) / "logs" / f"MISSION-{started.date().isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def run_mission(
    cfg: dict[str, Any],
    *,
    root: str | Path | None = None,
    hours: float | None = None,
    max_turns: int | None = None,
    provider: str | None = None,
    dry_run: bool = False,
    base_ref: str | None = None,
    brief: str | Path | None = None,
    runner: Runner | None = None,
    acceptance_commands: Sequence[Sequence[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Conduct one bounded Freebuff mission; never commit or touch main."""
    config = settings(cfg)
    selected = str(provider or config["provider"]).strip() or config["provider"]
    started = now or datetime.now(UTC)
    base_dir = Path(root) if root else config_mod.REPO_ROOT
    date = started.strftime("%Y-%m-%d")
    branch = f"{config['branch_prefix']}/mission-{date}"
    worktree = base_dir / config["worktrees"] / f"mission-{date}"

    brief_text = read_brief(brief, base_dir) if brief else None
    scan_payload = gaps_mod.scan(cfg, root=base_dir)
    candidates = _build_candidates(scan_payload)
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "branch": branch,
            "worktree": str(worktree),
            "candidates": candidates,
            "reason": "dry_run: no worktree, prompt or model call",
        }

    usable, why = available(cfg, selected)
    if not usable:
        return {
            "ok": False,
            "branch": branch,
            "worktree": str(worktree),
            "reason": why,
            "candidates": candidates,
        }

    worktree = _ensure_worktree(base_dir, branch, worktree, base_ref)
    start_commit = _git(worktree, "rev-parse", "HEAD").stdout.strip()
    # ``--hours`` is hours; the config value is already in minutes. The old
    # expression multiplied both by 60, turning ``--hours 2`` into two minutes.
    budget_seconds = (
        float(hours) * 3600.0
        if hours is not None
        else float(config["max_minutes"]) * 60.0
    )
    deadline = time.monotonic() + budget_seconds
    turn_limit = max(1, int(max_turns if max_turns is not None else config["max_turns"]))
    runner = runner or _default_runner(cfg, selected)
    commands = list(acceptance_commands) if acceptance_commands is not None else _acceptance_commands()
    turns: list[dict[str, Any]] = []
    stop_reason: str | None = None
    previous: dict[str, Any] | None = None
    consecutive_failures = 0

    _journal(
        cfg,
        {
            "event": "mission_start",
            "branch": branch,
            "worktree": str(worktree),
            "candidates": [item["id"] for item in candidates],
        },
    )
    for turn in range(1, turn_limit + 1):
        if time.monotonic() >= deadline:
            stop_reason = "wall-clock budget reached"
            break
        for name in STOP_FILES:
            stop_path = config_mod.data_dir(cfg) / name
            if stop_path.exists():
                stop_reason = f"stop file: {stop_path.name}"
                break
        if stop_reason:
            break

        scan_payload = gaps_mod.scan(cfg, root=worktree)
        candidates = _build_candidates(scan_payload)
        prompt = build_turn_prompt(
            worktree=worktree,
            branch=branch,
            candidates=candidates,
            turn=turn,
            max_turns=turn_limit,
            last=previous,
            brief=brief_text,
            provider=selected,
        )
        result = runner(prompt, worktree, config["checkin_s"])
        # The mission is review-only. If Freebuff committed despite the brief,
        # fold that commit back into the index and leave the branch where it was.
        head_after = _git(worktree, "rev-parse", "HEAD").stdout.strip()
        uncommitted = head_after != start_commit
        if uncommitted:
            reset = _git(worktree, "reset", "--soft", start_commit)
            if reset.returncode != 0:
                stop_reason = "could not uncommit Freebuff's commit: " + (
                    reset.stderr or reset.stdout
                ).strip()[:300]
                turns.append(
                    {
                        "turn": turn,
                        "provider": str(result.get("provider") or selected),
                        "changed": [],
                        "reason": stop_reason,
                        "output": str(result.get("stdout") or "")[-1800:],
                        "acceptance_reason": "not run: commit could not be folded back",
                        "acceptance": [],
                        "rails": {"ok": False, "reasons": [stop_reason]},
                    }
                )
                break
        changed, patch, numstat, porcelain = _stage_changes(worktree)
        verdict = rails.evaluate(
            patch=patch,
            numstat=numstat,
            porcelain=porcelain,
            limits=rails.Limits(
                max_files=int(
                    config_mod.get(cfg, "self_build", "max_files", default=8) or 8
                ),
                max_lines=int(
                    config_mod.get(cfg, "self_build", "max_lines", default=400) or 400
                ),
            ),
        ) if changed else None
        # Acceptance runs the patch's code (pytest imports a new conftest.py),
        # so a patch rails refused is never executed.
        if not changed:
            acceptance = {"ok": None, "reason": "no changes", "commands": []}
        elif verdict is None or not verdict.ok:
            acceptance = {"ok": None, "reason": "acceptance: not run (rails refused)", "commands": []}
        else:
            acceptance = _run_acceptance(
                worktree, commands, timeout_s=config["accept_timeout_s"]
            )
        changed_files = [
            line[3:].strip()
            for line in porcelain.splitlines()
            if len(line) > 3 and line[3:].strip()
        ]
        reason = str(result.get("reason") or "provider returned no reason")
        row = {
            "turn": turn,
            "provider": str(result.get("provider") or selected),
            "changed": changed_files,
            "reason": reason,
            "output": str(result.get("stdout") or "")[-1800:],
            "acceptance_reason": str(acceptance.get("reason") or ""),
            "acceptance": acceptance.get("commands") or [],
            "rails": {
                "ok": verdict.ok if verdict else False,
                "reasons": list(verdict.reasons) if verdict else ["no changes"],
            },
            "uncommitted": uncommitted,
        }
        turns.append(row)
        _journal(cfg, {"event": "turn_end", **{k: row[k] for k in ("turn", "reason", "changed")}, "rails": row["rails"], "acceptance": row["acceptance_reason"]})

        if "login" in reason.lower():
            stop_reason = f"{selected} blocked: {reason}"
            break
        if result.get("blocked") and not (changed and acceptance.get("ok")):
            stop_reason = f"{selected} blocked: {reason}"
            break
        if not changed:
            consecutive_failures += 1
            if consecutive_failures >= 3:
                stop_reason = "three consecutive turns made no changes"
                break
        elif verdict is not None and not verdict.ok:
            stop_reason = "rails refused the staged change: " + "; ".join(verdict.reasons)
            break
        elif not acceptance.get("ok"):
            consecutive_failures += 1
            if consecutive_failures >= 3:
                stop_reason = "three consecutive turns failed acceptance"
                break
        else:
            consecutive_failures = 0
        previous = row

    final_acceptance = turns[-1].get("acceptance") if turns else []
    acceptance_failed = any(item.get("exit") != 0 for item in final_acceptance)
    if stop_reason is None and acceptance_failed:
        stop_reason = "turn budget reached with failing acceptance"
    elif stop_reason is None and not any(row.get("changed") for row in turns):
        stop_reason = "turn budget reached without a qualified change"

    staged = bool(_git(worktree, "status", "--porcelain").stdout.strip())
    report = _report(
        cfg=cfg,
        branch=branch,
        worktree=worktree,
        started=started,
        turns=turns,
        stop_reason=stop_reason,
        candidates=candidates,
        staged=staged,
    )
    _journal(
        cfg,
        {
            "event": "mission_end",
            "branch": branch,
            "turns": len(turns),
            "stop_reason": stop_reason,
            "report": str(report),
        },
    )
    return {
        "ok": stop_reason is None,
        "branch": branch,
        "worktree": str(worktree),
        "report": str(report),
        "turns": turns,
        "stop_reason": stop_reason,
        "candidates": candidates,
        "staged": staged,
        "committed": False,
    }


def _default_runner(cfg: dict[str, Any], provider: str = "freebuff") -> Runner:
    def run(prompt: str, cwd: Path, timeout_s: float) -> dict[str, Any]:
        return offload_mod.run(
            cfg,
            provider,
            prompt,
            cwd=str(cwd),
            timeout_s=timeout_s,
        )

    return run
