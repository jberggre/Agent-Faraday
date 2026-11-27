"""The night shift: Faraday builds itself out, and a rail stops it going wrong.

One item at a time, in a disposable worktree, from a branch that is not `main`:

    propose -> apply -> rails -> accept -> review -> commit -> merge

The proposer is a free CLI agent in read-only mode. It never edits a file: it
returns one unified diff, Faraday applies it, and `rails` decides whether the
paths, the size and the added lines are acceptable. Acceptance is the
repository's own commands - ruff, pytest, the roster lint - run in the worktree.
An independent reviewer from a different provider family must then say
`VERDICT: APPROVE`; a reviewer that cannot be reached means the item keeps its
branch and is not merged, which is the honest outcome for "nobody checked it".

Nothing here can reach `main`, push, deploy, install or use `sudo`. The frozen
list in `rails.py` includes this module: the leash is not editable by the thing
on it. Every decision is one line in `logs/self_build.jsonl` and one section of
`docs/self-build/RUN-<date>.md` on the branch, and the owner gets Telegram
messages as it goes.
"""
from __future__ import annotations

import ast
import difflib
import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import gaps as gaps_mod
from . import needs_owner as needs_owner_mod
from . import notify as notify_mod
from . import offload as offload_mod
from . import rails, sensors

DIFF_RE = re.compile(r"```diff[ \t]*\r?\n(.*?)\r?\n```", re.DOTALL | re.IGNORECASE)
VERDICT_RE = re.compile(r"^[ \t]*VERDICT:[ \t]*(APPROVE|REJECT)\b[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)
DEFAULT_AGENTS = "gemini,gemini-alt,faraday-moe"
DEFAULT_REVIEWERS = "qwen,faraday-gemma,faraday-moe"
EXCERPT_CHARS = 2500
PROMPT_EXCERPT_BUDGET = 5000
TAIL_CHARS = 4000
# Environment names git and acceptance children may inherit. Telegram and other
# service secrets stay out even when systemd loaded a whole .env for delivery.
RUNTIME_ENV_KEEP = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "USER",
    "SHELL",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
)
# How much of the shared night log reaches one prompt. Every model in the shift
# reads the same file; this is the window it sees, not a second source of truth.
LOG_PROMPT_CHARS = 2500
LOG_REVIEW_CHARS = 2000
NOTE_CHARS = 800


class SelfBuildError(RuntimeError):
    """The shift cannot start: bad config, no git, no base commit."""


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
def settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """`self_build:` with the defaults the shipped config also states."""
    node = config_mod.get(cfg, "self_build", default={}) or {}
    if not isinstance(node, dict):
        raise SelfBuildError("self_build config must be a mapping")

    def names(key: str, fallback: str) -> list[str]:
        raw = node.get(key, fallback)
        if isinstance(raw, str):
            raw = [part.strip() for part in raw.split(",") if part.strip()]
        return [str(item) for item in (raw or []) if str(item).strip()]

    try:
        return {
            "enabled": bool(node.get("enabled", True)),
            "branch_prefix": str(node.get("branch_prefix") or "self-build").strip("/"),
            "worktrees": str(node.get("worktrees") or ".worktrees"),
            "work_hours": float(node.get("work_hours", 6)),
            "max_items": int(node.get("max_items", 2)),
            "max_handoffs": int(node.get("max_handoffs", 12)),
            "max_consecutive_failures": int(node.get("max_consecutive_failures", 3)),
            "max_files": int(node.get("max_files", 8)),
            "max_lines": int(node.get("max_lines", 400)),
            "max_gpu_c": float(node.get("max_gpu_c", 78)),
            "min_disk_free_pct": float(node.get("min_disk_free_pct", 10)),
            "wait_for_quota": bool(node.get("wait_for_quota", True)),
            "max_quota_wait_hours": float(node.get("max_quota_wait_hours", 12)),
            "attempts_per_provider": max(1, int(node.get("attempts_per_provider", 3))),
            "proposers": names("proposers", DEFAULT_AGENTS),
            "reviewers": names("reviewers", DEFAULT_REVIEWERS),
            "accept_timeout_s": float(node.get("accept_timeout_s", 900)),
            "heartbeat_s": float(node.get("heartbeat_s", 3600)),
            "keep_worktrees": bool(node.get("keep_worktrees", False)),
            "telegram_env_file": str(
                node.get("telegram_env_file") or "~/.config/faraday/secrets.env"
            ),
        }
    except (TypeError, ValueError) as exc:
        raise SelfBuildError(f"self_build values must be numbers where numbers belong: {exc}") from exc


# --------------------------------------------------------------------------
# Delivery
# --------------------------------------------------------------------------
def delivery_credentials(path: str | os.PathLike[str]) -> dict[str, str]:
    """Only the two Telegram names, read for delivery - never exported."""
    target = Path(path).expanduser()
    wanted = {"FARADAY_TELEGRAM_TOKEN", "FARADAY_TELEGRAM_CHAT_ID"}
    found: dict[str, str] = {}
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return found
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key in wanted:
            found[key] = value.strip().strip("'\"")
    return found


def build_notifier(cfg: dict[str, Any], *, env_file: str | None = None) -> Any | None:
    """A Telegram sender, or None. Missing credentials are reported, not faked."""
    values = delivery_credentials(env_file or settings(cfg)["telegram_env_file"])
    token = values.get("FARADAY_TELEGRAM_TOKEN") or os.environ.get("FARADAY_TELEGRAM_TOKEN", "")
    chat = values.get("FARADAY_TELEGRAM_CHAT_ID") or os.environ.get("FARADAY_TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        return None
    try:
        return notify_mod.TelegramNotifier(token, chat)
    except notify_mod.NotifyError:
        return None


# --------------------------------------------------------------------------
# Git
# --------------------------------------------------------------------------
def _git_env() -> dict[str, str]:
    """Only the environment git and its hooks need, never service secrets."""
    return {
        key: value
        for key, value in os.environ.items()
        if key in RUNTIME_ENV_KEEP or key.startswith("GIT_")
    }


def _git(
    cwd: Path,
    *args: str,
    timeout: float = 120.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=env if env is not None else _git_env(),
        check=False,
    )


def _git_ok(cwd: Path, *args: str) -> tuple[bool, str]:
    result = _git(cwd, *args)
    output = (result.stdout + result.stderr).strip()
    return result.returncode == 0, output


def _paths_at(root: Path, ref: str) -> set[str]:
    """Names present at a ref, used to avoid re-proposing landed work."""
    result = _git(root, "ls-tree", "-r", "--name-only", ref)
    return set(result.stdout.splitlines()) if result.returncode == 0 else set()


def _checkout_paths(root: Path) -> set[str]:
    """Files present in the index or working tree, committed or not.

    A seed that adds a file must not be selected again while that file is
    sitting staged or untracked in the base checkout. Committing is a separate
    owner action; the selector still has to see the work as present.
    """
    result = _git(root, "ls-files", "--cached", "--others", "--exclude-standard")
    return set(result.stdout.splitlines()) if result.returncode == 0 else set()


def ensure_integration(root: Path, branch: str, worktree: Path, base: str | None = None) -> Path:
    """Create (or reuse) the night's integration worktree. Never checks out main."""
    if worktree.exists():
        ok, _ = _git_ok(worktree, "rev-parse", "--is-inside-work-tree")
        if not ok:
            raise SelfBuildError(f"{worktree} exists and is not a git worktree")
        return worktree
    if not (root / ".git").exists() and not _git_ok(root, "rev-parse", "--git-dir")[0]:
        raise SelfBuildError(f"{root} is not a git checkout")
    exists, _ = _git_ok(root, "rev-parse", "--verify", branch)
    args = ["worktree", "add", str(worktree)]
    args += [branch] if exists else ["-b", branch, base or "HEAD"]
    result = _git(root, *args)
    if result.returncode != 0:
        raise SelfBuildError(
            f"could not create worktree at {worktree}: {(result.stderr or result.stdout).strip()}"
        )
    return worktree


def make_item_worktree(shift: Shift, item: dict[str, Any]) -> Path:
    """One branch and one worktree per item, based on the integration branch."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(item["id"]))[:48]
    # Git cannot hold both `self-build/night-X` and `self-build/night-X/item`:
    # a ref is a path, so the integration branch may not also be a directory.
    branch = f"{shift.settings['branch_prefix']}/item-{shift.date}/{slug}"
    path = shift.root / shift.settings["worktrees"] / f"item-{slug}"
    if path.exists():
        _git(shift.root, "worktree", "remove", "--force", str(path))
        shutil.rmtree(path, ignore_errors=True)
    shutil.rmtree(path, ignore_errors=True)
    _git(shift.root, "worktree", "prune")
    stale, _ = _git_ok(shift.root, "rev-parse", "--verify", branch)
    if stale:
        # A previous shift may have been stopped after creating the branch and
        # before it merged. Retry from tonight's head instead of refusing the
        # item; the abandoned commit stays in the reflog, and the journal says so.
        _git(shift.root, "branch", "-f", branch, shift.branch)
        _journal(shift, {"event": "item_branch_reset", "id": item["id"], "branch": branch})
    args = ["worktree", "add", str(path)]
    args += [branch] if stale else ["-b", branch, shift.branch]
    result = _git(shift.root, *args)
    if result.returncode != 0:
        raise SelfBuildError(
            f"could not create item worktree: {(result.stderr or result.stdout).strip()}"
        )
    shift.branches[item["id"]] = branch
    return path


def discard_worktree(shift: Shift, path: Path) -> None:
    if shift.settings["keep_worktrees"]:
        return
    _git(shift.root, "worktree", "remove", "--force", str(path))
    shutil.rmtree(path, ignore_errors=True)


def reset_worktree(path: Path) -> None:
    """Throw away an unaccepted patch. The worktree is disposable by construction."""
    _git(path, "reset", "--hard", "HEAD")
    _git(path, "clean", "-fd")


# --------------------------------------------------------------------------
# Items
# --------------------------------------------------------------------------
def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """A seed is YAML frontmatter plus a Markdown plan body."""
    match = FRONTMATTER_RE.match(text.strip())
    if not match:
        return {}, text
    try:
        import yaml

        meta = yaml.safe_load(match.group(1)) or {}
    except Exception:  # noqa: BLE001 - a malformed seed is skipped, not fatal
        return {}, text
    if not isinstance(meta, dict):
        return {}, text
    return meta, match.group(2).strip()


def load_seeds(root: Path) -> list[dict[str, Any]]:
    """Every handwritten item under docs/self-build/backlog/."""
    seeds: list[dict[str, Any]] = []
    directory = root / "docs" / "self-build" / "backlog"
    if not directory.is_dir():
        return seeds
    for path in sorted(directory.glob("*.md")):
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if not meta.get("id") or not meta.get("title"):
            continue
        acceptance = meta.get("acceptance") or []
        seeds.append(
            {
                "id": str(meta["id"]),
                "title": str(meta["title"]),
                "class": str(meta.get("class") or "build"),
                "score": float(meta.get("score") or 0),
                "files": [str(entry) for entry in (meta.get("files") or [])],
                "new_files": [str(entry) for entry in (meta.get("new_files") or [])],
                "context": [str(entry) for entry in (meta.get("context") or [])],
                "acceptance": [
                    [str(part) for part in entry]
                    for entry in acceptance
                    if isinstance(entry, (list, tuple)) and entry
                ],
                "why": str(meta.get("why") or ""),
                "evidence": f"docs/self-build/backlog/{path.name}",
                "plan": body,
                "blocked_reason": "",
                "source": "seed",
            }
        )
    return seeds


def render_plan(item: dict[str, Any]) -> str:
    """The plan a generated candidate ships with: evidence, change, acceptance."""
    acceptance = item.get("acceptance") or []
    acceptance_lines = (
        "\n".join(f"- `{shlex.join(command)}`" for command in acceptance)
        or "- None: this item is a design target, not a patch."
    )
    return f"""# {item['id']} — {item['title']}

## Problem

{string_or(item.get('why'), 'No reason recorded.')}

## Evidence

{string_or(item.get('evidence'), 'No evidence recorded.')}

## Change

Files this item may touch: {', '.join(f'`{path}`' for path in item.get('files') or []) or 'none'}.

## Acceptance

{acceptance_lines}

The night shift additionally runs `ruff check`, the full `pytest` suite and
`python -m faraday_ops agents --lint` in the item's worktree. Every one must
exit 0; the first failure is fed back to the proposer.

## Risks

This is a machine-generated plan from a measured gap. It is deliberately small:
the rails refuse anything over a few files or a few hundred lines, any frozen
path, and any added line that shells out, pushes, installs or reads a credential.

## Rollback

The item branch is `self-build/item-<date>/<id>`; the integration branch is
`self-build/<date>`. Neither is `main`. Deleting the integration branch removes
the whole night, and nothing was pushed.

## Out of scope

Anything in `rails.FROZEN_PATHS`, owner policy in `config/`, deployment, sudo,
new dependencies, and any decision that spends money or messages a customer.
"""


def string_or(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    return text or fallback


def select_items(
    scan_payload: dict[str, Any],
    seeds: Sequence[dict[str, Any]],
    *,
    limit: int,
    existing: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Seeds first, then generated build candidates, by score. Never plan_only."""
    # Handwritten seeds are the owner's intent and carry the fuller plans, so
    # they are chosen first; the scan fills any remaining slots. Two candidates
    # targeting the same files are the same piece of work.
    seed_items: list[dict[str, Any]] = []
    covered: set[tuple[str, ...]] = set()
    for item in sorted(seeds, key=lambda entry: (-float(entry.get("score") or 0), entry["id"])):
        if item.get("class") != "build" or not item.get("acceptance"):
            continue
        if rails.plan_paths_violations(item.get("files") or []):
            continue
        new_files = item.get("new_files") or []
        if existing and new_files and set(new_files) <= existing:
            continue
        seed_items.append(item)
        covered.add(tuple(sorted(item.get("files") or [])))
    generated: list[dict[str, Any]] = []
    for item in scan_payload.get("candidates") or []:
        if len(seed_items) + len(generated) >= limit:
            break
        if item.get("class") != "build" or not item.get("acceptance"):
            continue
        files = item.get("files") or []
        # A generated "module has no test" item is already finished when that
        # test exists on the base branch; retrying it would re-land the same file.
        if (
            existing
            and str(item.get("id") or "").startswith("GAP-TESTS-")
            and files
            and set(files) <= existing
        ):
            continue
        key = tuple(sorted(files))
        if key in covered:
            continue
        if rails.plan_paths_violations(item.get("files") or []):
            continue
        generated.append({**item, "plan": render_plan(item)})
        covered.add(key)
    return (seed_items + generated)[: max(0, limit)]


# --------------------------------------------------------------------------
# One shift
# --------------------------------------------------------------------------
AgentCall = Callable[[str, str, Path, threading.Event], dict[str, Any]]


ITEM_STATES = (
    "proposed",
    "planned",
    "handed_off",
    "applied",
    "verified",
    "landed",
    "rejected",
    "blocked",
)


def _transition(
    shift: Shift, result: dict[str, Any], state: str, detail: str = ""
) -> None:
    """Record one reachable state change in the result and the journal."""
    if state not in ITEM_STATES:
        raise SelfBuildError(f"unknown item state: {state}")
    result["state"] = state
    result.setdefault("transitions", []).append(
        {"state": state, "detail": (detail or "")[:300]}
    )
    _journal(
        shift,
        {
            "event": "item_state",
            "id": result["id"],
            "state": state,
            "detail": (detail or "")[:300],
        },
    )


@dataclass
class Shift:
    """Everything one night needs, injectable so a test can run it offline."""

    root: Path
    branch: str
    date: str
    settings: dict[str, Any]
    budget: rails.Budget
    limits: rails.Limits
    cfg: dict[str, Any] = field(default_factory=dict)
    integration: Path | None = None
    journal: Path | None = None
    agent: AgentCall | None = None
    notifier: Any | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    state: rails.ShiftState = field(default_factory=rails.ShiftState)
    branches: dict[str, str] = field(default_factory=dict)
    acceptance_defaults: list[list[str]] = field(default_factory=list)
    last_say_at: float = 0.0
    night_log: Path | None = None


def default_agent(cfg: dict[str, Any]) -> AgentCall:
    """One provider, one prompt, the existing supervised runner."""

    def call(provider: str, prompt: str, cwd: Path, cancel: threading.Event) -> dict[str, Any]:
        return offload_mod.run(
            cfg,
            provider,
            prompt,
            cwd=str(cwd),
            cancel=cancel,
        )

    return call


def default_acceptance() -> list[list[str]]:
    """The repository's own gates, run through this interpreter (the venv)."""
    return [
        [sys.executable, "-m", "ruff", "check", "faraday_ops", "tests", "daemons", "mcp_servers"],
        [sys.executable, "-m", "pytest", "-q", "tests"],
        [sys.executable, "-m", "faraday_ops", "agents", "--lint"],
    ]


def _journal(shift: Shift, record: dict[str, Any]) -> None:
    if shift.journal is None:
        return
    shift.journal.parent.mkdir(parents=True, exist_ok=True)
    payload = {"at": datetime.now(UTC).isoformat(), **record}
    with shift.journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")


def _say(shift: Shift, text: str) -> bool:
    """Telegram if it exists. A delivery failure is journaled, never fatal."""
    # Attempt time is recorded even when delivery fails: a broken channel must
    # not turn the hourly heartbeat into a once-a-minute retry loop.
    shift.last_say_at = time.monotonic()
    if shift.notifier is None:
        _journal(shift, {"event": "notify_skipped", "reason": "no delivery channel", "text": text})
        return False
    try:
        shift.notifier.send(text)
    except Exception as exc:  # noqa: BLE001 - a text must never stop a build
        _journal(shift, {"event": "notify_failed", "reason": str(exc)})
        return False
    return True


def _stop_files(shift: Shift) -> str | None:
    data = config_mod.data_dir(shift.cfg)
    for name in ("NIGHTSHIFT_STOP", "STOP"):
        path = data / name
        if path.exists():
            return str(path)
    return None


def _measured_stop(shift: Shift) -> str | None:
    gpu = sensors.gpu_temp_c()
    disk = sensors.disk_used_pct(shift.root)
    return shift.budget.stop_reason(
        now=datetime.now(UTC),
        handoffs=shift.state.handoffs,
        consecutive_failures=shift.state.consecutive_failures,
        gpu_c=gpu.value if gpu.measured else None,
        disk_used_pct=disk.value if disk.measured else None,
    )


def _heartbeat(shift: Shift) -> None:
    interval = max(60.0, float(shift.settings["heartbeat_s"]))
    while not shift.stop.wait(60.0):
        named = _stop_files(shift)
        if named:
            _journal(shift, {"event": "stop_file", "path": named})
            shift.stop.set()
            return
        measured = _measured_stop(shift)
        if measured:
            _journal(shift, {"event": "budget_stop", "reason": measured})
            shift.stop.set()
            return
        if time.monotonic() - shift.last_say_at >= interval:
            elapsed = (datetime.now(UTC) - shift.state.started).total_seconds() / 60.0
            _say(
                shift,
                f"Faraday night shift: {elapsed:.0f} min in, "
                f"{shift.state.handoffs} handoff(s), {shift.state.landed} landed. Still working.",
            )


# --------------------------------------------------------------------------
# Handoff
# --------------------------------------------------------------------------
def _excerpts(
    worktree: Path,
    files: Sequence[str],
    *,
    per_file: int = EXCERPT_CHARS,
    budget: int = PROMPT_EXCERPT_BUDGET,
) -> tuple[str, int]:
    parts: list[str] = []
    used = 0
    for name in files:
        path = worktree / name
        if path.is_file():
            try:
                body = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                body = f"(could not read: {exc})"
            body = body[:per_file]
        else:
            body = "(this file does not exist yet; create it)"
        block = f"\n### {name}\n```\n{body}\n```\n"
        if used + len(block) > budget:
            parts.append(f"\n### {name}\n(excerpt omitted for length)\n")
            continue
        used += len(block)
        parts.append(block)
    return "".join(parts), used


def _context_paths(worktree: Path, item: dict[str, Any]) -> list[str]:
    """Read-only files a proposer needs to see, never files it may write.

    A generated "add tests for module X" item names only `tests/test_X.py`, so
    the brief must also carry `faraday_ops/X.py` or a local model cannot write a
    test against it. Explicit `context:` entries extend the same list.
    """
    targets = {str(path) for path in item.get("files") or []}
    names: list[str] = [str(path) for path in item.get("context") or []]
    for target in sorted(targets):
        if target.startswith("tests/test_") and target.endswith(".py"):
            module = f"faraday_ops/{target[len('tests/test_') : -3]}.py"
            if (worktree / module).is_file():
                names.append(module)
    seen = set(targets)
    unique: list[str] = []
    for name in names:
        if name and name not in seen:
            seen.add(name)
            unique.append(name)
    return unique


def extract_notes(text: str, *, limit: int = NOTE_CHARS) -> str:
    """The `NOTES:` line a model leaves for the next one. One line, capped."""
    found: list[str] = []
    for line in (text or "").splitlines():
        match = re.match(r"^[ \t]*NOTES?:[ \t]*(\S.*)$", line, re.IGNORECASE)
        if match:
            found.append(match.group(1).strip())
    return " ".join(found)[:limit]


def seconds_to_quota_reset(now: datetime) -> float:
    """The offload daily cap is counted by UTC date; this is the wait to a new one."""
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(0.0, (tomorrow - now).total_seconds()) + 60.0


def night_log_doc(shift: Shift) -> Path | None:
    if shift.integration is None:
        return None
    return shift.integration / "docs" / "self-build" / f"SHIFT-{shift.date}.md"


def start_night_log(shift: Shift, items: Sequence[dict[str, Any]]) -> None:
    """One Markdown file every model in this shift reads before it answers.

    The agents are read-only, so they cannot append to it themselves. Faraday
    carries their `NOTES:` lines into it and puts its tail in the next prompt.
    That keeps the collaboration real without giving a free CLI a write handle.
    """
    if shift.night_log is None:
        return
    shift.night_log.parent.mkdir(parents=True, exist_ok=True)
    listing = "\n".join(f"- `{entry['id']}` — {entry['title']}" for entry in items) or "- (none)"
    if shift.night_log.is_file():
        try:
            existing = shift.night_log.read_text(encoding="utf-8")
        except OSError:
            existing = ""
        if existing.startswith(f"# Night shift — {shift.date}"):
            # A restart is another shift in the same night: keep every note, so
            # the log stays a continuous record rather than the last process's.
            append_night_note(
                shift,
                "system",
                "shift",
                f"Shift restarted with {len(items)} item(s): "
                + ", ".join(entry["id"] for entry in items)
                + f" (budget {shift.budget.minutes:.0f} min, {shift.budget.max_handoffs} handoffs).",
            )
            return
    shift.night_log.write_text(
        f"""# Night shift — {shift.date}

## Goal

Leave `main` measurably better, one small verified change at a time, without ever
writing to `main`. Every model in this shift reads this file and leaves one
`NOTES:` line for the model that runs next; Faraday carries the note here.

## Ground rules

- Never `main`, never push, never deploy, never install, never `sudo`.
- Frozen paths are refused by `rails.py`; a refused item is quarantined, not retried.
- One diff per item; ruff, the full suite and `agents --lint` must pass.
- An independent reviewer from another provider family must say `VERDICT: APPROVE`.
- If you disagree with an earlier note, say so in your own `NOTES:` line.

## This shift

- Branch: `{shift.branch}` (nothing pushed)
- Budget: {shift.budget.minutes:.0f} min, {shift.budget.max_handoffs} handoffs, {shift.budget.max_items} item(s)
- Items, in order:
{listing}

## Log

""",
        encoding="utf-8",
    )


def append_night_note(shift: Shift, role: str, who: str, text: str) -> None:
    """Append one entry to the shared log and the journal. Never raises."""
    if shift.night_log is None:
        return
    body = (text or "").strip()[:NOTE_CHARS] or "(no note)"
    stamp = datetime.now(UTC).strftime("%H:%M UTC")
    try:
        shift.night_log.parent.mkdir(parents=True, exist_ok=True)
        with shift.night_log.open("a", encoding="utf-8") as handle:
            handle.write(f"\n### {stamp} — {role} ({who})\n\n{body}\n")
    except OSError as exc:
        _journal(shift, {"event": "night_log_failed", "reason": str(exc)})
        return
    _journal(shift, {"event": "night_log", "role": role, "provider": who, "note": body})


def read_night_log(shift: Shift, limit: int = LOG_PROMPT_CHARS) -> str:
    """The goal, the rules, and the most recent notes - never just the tail.

    A tail-only window would drop the goal once the shift had written enough,
    which is exactly the drift this log exists to prevent. The head is fixed and
    short; only the log body is truncated.
    """
    if shift.night_log is None or not shift.night_log.is_file():
        return ""
    try:
        text = shift.night_log.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    marker = "\n## Log\n"
    if marker in text:
        head, body = text.split(marker, 1)
        return (head.rstrip() + "\n\n## Recent notes\n" + body[-limit:]).strip()
    return text[-limit:]


def sync_night_log(shift: Shift) -> Path | None:
    """Copy the live log onto the night branch so the owner can read it there."""
    doc = night_log_doc(shift)
    if doc is None or shift.night_log is None or not shift.night_log.is_file():
        return None
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(shift.night_log.read_text(encoding="utf-8"), encoding="utf-8")
    return doc


def build_prompt(shift: Shift, item: dict[str, Any], worktree: Path, feedback: str) -> str:
    """The whole task in one text, with the output contract that makes it apply."""
    excerpts, _ = _excerpts(worktree, item.get("files") or [])
    shared = read_night_log(shift)
    budget = 11000
    head = f"""You are writing one patch for Project Faraday, a local-first Python repository.

## Item

{item['id']}: {item['title']}

{item.get('plan') or render_plan(item)}

## Shared shift log

Every model in this shift reads this. Notes from the proposer and reviewer before
you are the context for your change; the next model will read yours.

{shared or '(this is the first entry)'}

## Files

Only these paths may change: {', '.join(item.get('files') or [])}

Current content of those paths:
{excerpts}
"""
    contract = """
## Rules

- Work only inside the paths above. A change outside them is rejected.
- Do not add dependencies, run commands, push, deploy or touch `config/`, `deploy/`,
  `.github/`, `.githooks/`, `SOUL.md`, `AGENTS.md` or `mcp_servers/verifier_gate.py`.
- Keep it small: at most a few files and a few hundred lines.
- Output EXACTLY ONE fenced block tagged `diff`, containing a unified diff with
  `a/` and `b/` paths and enough context lines to apply with `git apply`.
- After the block, leave exactly one line starting `NOTES:` — what you changed,
  and what the reviewer or the next model should watch. No other prose.

If you cannot produce a valid patch, print one final line:
BLOCKED: <one sentence saying what you would need>
"""
    if feedback:
        head += f"\n## The last attempt was rejected\n\n{feedback[:3000]}\n"
    return (head + contract)[:budget]


def build_file_prompt(
    shift: Shift, item: dict[str, Any], worktree: Path, feedback: str
) -> str:
    """The full-file contract for a local proposer: content, never a patch."""
    excerpts, _ = _excerpts(worktree, item.get("files") or [])
    context = _context_paths(worktree, item)
    context_excerpts, _ = (
        _excerpts(worktree, context, per_file=8000, budget=14000) if context else ("", 0)
    )
    shared = read_night_log(shift)
    listing = ", ".join(item.get("files") or [])
    head = f"""You are writing complete file content for Project Faraday, a local-first Python repository.

## Item

{item['id']}: {item['title']}

{item.get('plan') or render_plan(item)}

## Shared shift log

Every model in this shift reads this. Notes from the proposer and reviewer before
you are the context for your change; the next model will read yours.

{shared or '(this is the first entry)'}

## Files

Only these paths may change: {listing}

Current content of those paths:
{excerpts}

## Source context (read-only; never change these)

{context_excerpts or '(none)'}
"""
    contract = """
## Output contract

Return the COMPLETE content of every file you change - not a diff, not a patch.
Use exactly one block per file, with the path on the opening line:

```file path=<one of the allowed paths>
<the whole file, from its first line to its last>
```

Rules:

- Work only inside the paths listed above; anything else is rejected.
- Return only files that change. Do not return a file whose content is unchanged.
- Never return an empty file: deleting a file is refused.
- Keep the file focused: at most about 12 tests and 180 lines. A complete short
  file is better than a long one that is cut off mid-line.
- No ellipses, no `...`, no placeholders, no prose inside a file block.
- Faraday turns your blocks into a unified diff, runs `git apply --check`, and
  judges the result with the same rails and tests as any other proposal.
- After the last block, leave exactly one line starting `NOTES:` - what you
  changed and what the reviewer should watch. No other prose.

If you cannot produce complete content, print one final line:
BLOCKED: <one sentence saying what you would need>
"""
    if feedback:
        head += f"\n## The last attempt was rejected\n\n{feedback[:3000]}\n"
    return (head + contract)[:22000]


def extract_diff(text: str) -> str:
    """The one fenced diff, or an empty string. Prose is ignored, not trusted."""
    blocks = DIFF_RE.findall(text or "")
    if not blocks:
        return ""
    return max(blocks, key=len).strip() + "\n"


DIFF_PATH_RES = (
    re.compile(r"^diff --git a/(\S+) b/(\S+)"),
    re.compile(r"^(?:\+\+\+|---) [ab]/(\S+)"),
    re.compile(r"^(?:rename|copy) (?:from|to) (\S+)"),
)


def diff_paths(diff: str) -> list[str]:
    """Every path a unified diff names, including rename and copy targets."""
    found: list[str] = []
    for line in (diff or "").splitlines():
        for pattern in DIFF_PATH_RES:
            match = pattern.match(line)
            if match:
                for name in match.groups():
                    cleaned = name.strip().strip('"').removeprefix("./")
                    if cleaned and cleaned != "/dev/null" and cleaned not in found:
                        found.append(cleaned)
    return found


def paths_outside(diff: str, allowed: Sequence[str]) -> list[str]:
    """The paths a diff touches that the item did not name."""
    allowed_set = {str(entry).strip().removeprefix("./") for entry in allowed}
    return [path for path in diff_paths(diff) if path not in allowed_set]


FILE_FENCE_RE = re.compile(r"^\s*```+\s*file\s+path=(\S+)\s*$", re.IGNORECASE)
FENCE_END_RE = re.compile(r"^\s*```+\s*$")


def extract_files(text: str, allowed: Sequence[str]) -> tuple[dict[str, str], str]:
    """Complete files from a local model's reply, bounded to the item's paths.

    The local proposals are content, not patches: a small model can copy a whole
    file far more reliably than it can count hunk lines. Nothing is written yet;
    Faraday synthesizes the diff below and the rails still judge the result.
    """
    allowed_set = {str(item).strip() for item in allowed}
    found: dict[str, str] = {}
    problems: list[str] = []
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        match = FILE_FENCE_RE.match(lines[i])
        if match is None:
            i += 1
            continue
        name = match.group(1).strip().strip("`").removeprefix("./")
        i += 1
        body: list[str] = []
        while i < len(lines) and FENCE_END_RE.match(lines[i]) is None:
            body.append(lines[i])
            i += 1
        i += 1
        if name not in allowed_set:
            problems.append(f"{name} is outside the item's allowed paths")
            continue
        content = "\n".join(body).strip("\n")
        if not content.strip():
            problems.append(f"{name} was returned empty; deleting a file is refused")
            continue
        if name in found:
            problems.append(f"{name} was returned twice")
            continue
        found[name] = content + "\n"
    return found, "; ".join(problems)


def synthesize_patch(worktree: Path, files: dict[str, str]) -> str:
    """Turn complete file contents into one `git apply`-able unified diff."""
    chunks: list[str] = []
    for name, content in files.items():
        target = worktree / name
        new_lines = content.splitlines(keepends=True)
        if not new_lines:
            continue
        if target.is_file():
            old_lines = target.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines(keepends=True)
            body = list(
                difflib.unified_diff(
                    old_lines, new_lines, fromfile=f"a/{name}", tofile=f"b/{name}", n=3
                )
            )
            if not body:
                continue
            chunks.append(f"diff --git a/{name} b/{name}\n" + "".join(body))
        else:
            body = list(
                difflib.unified_diff(
                    [], new_lines, fromfile="/dev/null", tofile=f"b/{name}", n=3
                )
            )
            chunks.append(
                f"diff --git a/{name} b/{name}\nnew file mode 100644\n" + "".join(body)
            )
    return ("\n".join(chunks).rstrip() + "\n") if chunks else ""


def apply_diff(worktree: Path, diff: str) -> tuple[bool, str]:
    """`git apply --check`, then apply. A malformed patch changes nothing."""
    scratch = worktree / ".faraday"
    scratch.mkdir(parents=True, exist_ok=True)
    patch = scratch / "proposal.diff"
    patch.write_text(diff, encoding="utf-8")
    check = _git(worktree, "apply", "--check", "--whitespace=nowarn", str(patch))
    if check.returncode != 0:
        return False, f"git apply --check failed: {(check.stderr or check.stdout).strip()[:1500]}"
    applied = _git(worktree, "apply", "--whitespace=nowarn", str(patch))
    if applied.returncode != 0:
        return False, f"git apply failed: {(applied.stderr or applied.stdout).strip()[:1500]}"
    return True, ""


def stage_and_judge(shift: Shift, worktree: Path) -> rails.Verdict:
    """Stage everything, then let the rails read the actual result, not the text."""
    _git(worktree, "add", "-A")
    numstat = _git(worktree, "diff", "--cached", "--numstat").stdout
    patch = _git(worktree, "diff", "--cached", "--no-color").stdout
    porcelain = _git(worktree, "status", "--porcelain").stdout
    return rails.evaluate(
        patch=patch, numstat=numstat, porcelain=porcelain, limits=shift.limits
    )


# What an acceptance child may inherit. It runs model-written code (tests and
# conftest.py included), so the session bus, the runtime dir and the XDG homes
# stay out, and HOME points at the sandbox's private /tmp. The gate's own
# behavioural check nests a bwrap inside this one (measured: the gate tests
# pass inside it); on a host without bwrap it cannot reach systemd-run either.
SANDBOX_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "USER")
SANDBOX_HOME = "/tmp"


class SandboxUnavailable(OSError):
    """Neither bubblewrap nor a namespaced systemd-run is usable here."""


def _acceptance_env(worktree: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key in SANDBOX_ENV_KEEP}
    scratch = worktree / ".faraday" / "data"
    scratch.mkdir(parents=True, exist_ok=True)
    env["HOME"] = SANDBOX_HOME
    env["TMPDIR"] = SANDBOX_HOME
    env["FARADAY_DATA_DIR"] = str(scratch)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _interpreter_paths() -> list[str]:
    """The interpreter trees an acceptance child needs, read-only."""
    paths: list[str] = []
    for value in (sys.prefix, sys.base_prefix, str(Path(sys.executable).resolve().parent.parent)):
        resolved = str(Path(value).resolve())
        if resolved not in paths:
            paths.append(resolved)
    return paths


@functools.cache
def _systemd_sandbox_usable() -> bool:
    """Whether a transient user unit can take a private network and home."""
    if not shutil.which("systemd-run"):
        return False
    try:
        probe = subprocess.run(
            [
                "systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect",
                "-p", "PrivateNetwork=yes", "-p", "ProtectHome=tmpfs", "--", "true",
            ],
            capture_output=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


def sandbox_argv(
    argv: Sequence[str], worktree: Path, env: dict[str, str], *, timeout_s: float = 600.0
) -> list[str] | None:
    """`argv` wrapped so only the worktree is writable and nothing else is reachable.

    bubblewrap first: no network, no home directory, private /tmp, system
    directories and the interpreter read-only, `.git` read-only. Without it, a
    transient user unit of the same shape. None when neither works: the caller
    refuses rather than run model-written code as the owner.
    """
    worktree = Path(worktree).resolve()
    from .workbench import sandbox as sandbox_mod

    if sandbox_mod.available():
        return sandbox_mod.wrap(list(argv), worktree, "workspace-write")
    if _systemd_sandbox_usable():
        command = [
            "systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect",
            "-p", "PrivateNetwork=yes",
            "-p", "ProtectHome=tmpfs",
            "-p", "PrivateTmp=yes",
            "-p", "NoNewPrivileges=yes",
            "-p", "ProtectSystem=strict",
            "-p", "UnsetEnvironment=DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR",
            "-p", f"RuntimeMaxSec={max(1, int(timeout_s))}",
            "-p", f"BindPaths={worktree}",
            f"--working-directory={worktree}",
        ]
        for path in _interpreter_paths():
            if os.path.isdir(path) and not worktree.is_relative_to(path):
                command += ["-p", f"BindReadOnlyPaths={path}"]
        dotgit = worktree / ".git"
        if dotgit.exists():
            command += ["-p", f"BindReadOnlyPaths={dotgit}"]
        for key, value in env.items():
            command.append(f"--setenv={key}={value}")
        return [*command, "--", *argv]
    return None


def _sandboxed_run(
    argv: Sequence[str], worktree: Path, env: dict[str, str], *, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run one acceptance or lint command inside the sandbox, or refuse."""
    wrapped = sandbox_argv(argv, worktree, env, timeout_s=timeout)
    if wrapped is None:
        raise SandboxUnavailable(
            "neither bubblewrap nor a namespaced systemd-run is usable; "
            "refusing to run model-written code unsandboxed"
        )
    # systemd-run itself needs the runtime dir to reach the user manager; the
    # unit's own environment is what --setenv gives it, minus the bus.
    outer = env
    if wrapped[0] == "systemd-run":
        outer = {key: value for key, value in os.environ.items() if key in RUNTIME_ENV_KEEP}
    return subprocess.run(
        wrapped,
        cwd=str(worktree),
        env=outer,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _drop_unused_call_bindings(
    worktree: Path, files: Sequence[str], env: dict[str, str]
) -> list[str]:
    """Turn `value = call()` into `call()` when `value` is unused.

    Ruff's F841 fix deletes the whole assignment, which would drop a call that
    may have side effects. Keeping the call and dropping only the binding is the
    same safety-preserving edit, so it is done here with Ruff identifying the
    exact unused local.
    """
    if not files:
        return []
    try:
        result = _sandboxed_run(
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "--select",
                "F841",
                "--output-format",
                "json",
                *files,
            ],
            worktree,
            env,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode not in (0, 1):
        return []
    try:
        violations = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(violations, list):
        return []
    changed: list[str] = []
    for violation in violations:
        if violation.get("code") != "F841":
            continue
        filename = Path(str(violation.get("filename") or ""))
        if not filename.is_absolute():
            filename = worktree / filename
        try:
            relative = filename.resolve().relative_to(worktree.resolve())
            actual = worktree / relative
            source = actual.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        row = int((violation.get("location") or {}).get("row") or 0)
        node = next(
            (
                candidate
                for candidate in ast.walk(tree)
                if isinstance(candidate, ast.Assign) and candidate.lineno == row
            ),
            None,
        )
        if (
            node is None
            or len(node.targets) != 1
            or not isinstance(node.targets[0], ast.Name)
            or not isinstance(node.value, ast.Call)
        ):
            continue
        target = node.targets[0].id
        lines = source.splitlines(keepends=True)
        line = lines[row - 1]
        rest = line[node.col_offset :]
        match = re.match(rf"{re.escape(target)}\s*=\s*", rest)
        if not match:
            continue
        lines[row - 1] = line[: node.col_offset] + rest[match.end() :]
        updated = "".join(lines)
        if updated != source:
            actual.write_text(updated, encoding="utf-8")
            changed.append(str(relative))
    return changed


def _autofix_lint(worktree: Path, env: dict[str, str]) -> dict[str, Any] | None:
    """Apply Ruff's safe fixes before the gates, never its unsafe ones.

    Local models reliably copy the code and unreliably sort imports; import
    order is not a design decision, and making the model spend an attempt on it
    is how a shift spends its night. `--fix` without `--unsafe-fixes` only takes
    edits Ruff marks safe.
    """
    changed = _git(worktree, "diff", "--cached", "--name-only").stdout.splitlines()
    python = [name for name in changed if name.endswith(".py")]
    if not python:
        return None
    started = time.perf_counter()
    output = ""
    code = 0
    # RUF059 is marked unsafe because renaming a variable can affect a later
    # reference, but the rule only fires when there is none. It is the same
    # mechanical edit as the safe fixes above, so take it and leave the truly
    # semantic unsafe fixes (F841 deletes an assignment) to the model.
    for extra in ([], ["--unsafe-fixes", "--select", "RUF059"]):
        try:
            result = _sandboxed_run(
                [
                    sys.executable,
                    "-m",
                    "ruff",
                    "check",
                    "--fix",
                    "--quiet",
                    *extra,
                    *python,
                ],
                worktree,
                env,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "command": "ruff check --fix (safe fixes)",
                "exit": -1,
                "duration_ms": 0,
                "tail": str(exc),
            }
        code = max(code, result.returncode)
        output += result.stdout + result.stderr
    rewritten = _drop_unused_call_bindings(worktree, python, env)
    if rewritten:
        output += f"rewrote unused call bindings in {', '.join(rewritten)}"
    return {
        "command": "ruff check --fix (safe fixes, RUF059, F841 calls)",
        "exit": code,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "tail": output.strip()[-TAIL_CHARS:],
    }


def run_acceptance(
    shift: Shift, worktree: Path, item: dict[str, Any], *, fix_lint: bool = True
) -> dict[str, Any]:
    """Every gate command, in the worktree. The first failure is the diagnostic."""
    commands = [list(command) for command in shift.acceptance_defaults]
    commands += [list(command) for command in item.get("acceptance") or []]
    runs: list[dict[str, Any]] = []
    env = _acceptance_env(worktree)
    if sandbox_argv(["true"], worktree, env) is None:
        return {
            "ok": False,
            "reason": (
                "no sandbox: neither bubblewrap nor a namespaced systemd-run is usable, "
                "and acceptance runs model-written code"
            ),
            "runs": runs,
        }
    autofix = _autofix_lint(worktree, env) if fix_lint else None
    if autofix is not None:
        runs.append(autofix)
        _journal(
            shift,
            {
                "event": "lint_autofix",
                "id": item["id"],
                "exit": autofix["exit"],
            },
        )
    for command in commands:
        argv = [sys.executable if part == "python" else part for part in command]
        started = time.perf_counter()
        try:
            result = _sandboxed_run(
                argv, worktree, env, timeout=float(shift.settings["accept_timeout_s"])
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "reason": f"acceptance timed out: {shlex.join(command)}",
                "runs": runs,
            }
        except OSError as exc:
            return {"ok": False, "reason": f"acceptance could not start: {exc}", "runs": runs}
        duration = int((time.perf_counter() - started) * 1000)
        tail = (result.stdout + result.stderr).strip()[-TAIL_CHARS:]
        runs.append(
            {
                "command": shlex.join(command),
                "exit": result.returncode,
                "duration_ms": duration,
                "tail": tail,
            }
        )
        if result.returncode != 0:
            return {
                "ok": False,
                "reason": f"{shlex.join(command)} exited {result.returncode}",
                "runs": runs,
            }
    return {"ok": True, "reason": "every acceptance command exited 0", "runs": runs}


def _reviewers_for(shift: Shift, author: str) -> list[str]:
    """Every configured reviewer whose vendor quota is not the author's, in order.

    A list, not one name: when the free CLIs are out, the next entry may be a
    local model and the review must still happen.
    """
    try:
        known = offload_mod.providers(shift.cfg)
    except Exception:  # noqa: BLE001 - a broken provider entry means no reviewer
        return []
    family = known.get(author).family if author in known else ""
    eligible: list[str] = []
    for name in shift.settings["reviewers"]:
        provider = known.get(name)
        if provider is None or shutil.which(provider.binary) is None:
            continue
        if family and provider.family == family:
            continue
        eligible.append(name)
    return eligible


def local_proposer(shift: Shift) -> str | None:
    """An installed proposer that does not spend the free-CLI daily cap."""
    try:
        known = offload_mod.providers(shift.cfg)
    except Exception:  # noqa: BLE001 - a broken provider entry just means no fallback
        return None
    for name in shift.settings["proposers"]:
        provider = known.get(name)
        if (
            provider is not None
            and not provider.counts_against_cap
            and shutil.which(provider.binary)
        ):
            return name
    return None


def review_prompt(
    item: dict[str, Any], diff: str, shared: str = "", *, diff_limit: int = 18000
) -> str:
    return f"""You are the independent reviewer for one patch in Project Faraday.

Item: {item['id']} — {item['title']}

{item.get('plan') or render_plan(item)}

## Shared shift log

The proposer left a note here. If it disagrees with the patch, say so.

{shared or '(this is the first entry)'}

The patch has already applied cleanly and passed ruff, the full test suite and
the roster lint. Your job is the one thing tests cannot say: is this change
faithful to the plan, safe, and free of scope creep?

```diff
    {diff[:diff_limit]}
```

Answer in at most eight lines. Leave one line starting `NOTES:` for the next
model, then end with exactly one of:

VERDICT: APPROVE
VERDICT: REJECT <one sentence saying what must change>

Approve only if you would merge this yourself. You cannot edit files.
"""


def parse_verdict(text: str) -> tuple[bool, str]:
    matches = VERDICT_RE.findall(text or "")
    if not matches:
        return False, "the reviewer did not return a VERDICT line"
    decision, reason = matches[-1]
    if decision.upper() == "APPROVE":
        return True, "approved by an independent reviewer"
    return False, (reason or "rejected").strip()[:400]


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------
def _report_text(shift: Shift) -> str:
    header = [
        f"# Self-build run — {shift.date}",
        "",
        f"Branch: `{shift.branch}` (not `main`; nothing pushed).",
        f"Started: {shift.state.started.isoformat()}",
        (
            f"Budget: {shift.budget.minutes:.0f} min, "
            f"{shift.budget.max_handoffs} handoffs, {shift.budget.max_items} items."
        ),
        "",
        "| id | outcome | reason |",
        "|---|---|---|",
    ]
    rows = [
        f"| `{entry.get('id')}` | {entry.get('outcome')} | {str(entry.get('reason'))[:160]} |"
        for entry in shift.state.results
    ]
    if not rows:
        rows = ["| - | - | nothing attempted yet |"]
    tail = [
        "",
        "## Items",
        "",
    ]
    for entry in shift.state.results:
        tail.extend(
            [
                f"### {entry.get('id')} — {entry.get('outcome')}",
                "",
                f"State: {entry.get('state')}",
                f"Reason: {entry.get('reason')}",
                "",
                f"Plan: `docs/self-build/plans/{entry.get('id')}.md`",
                "",
            ]
        )
        for run in entry.get("acceptance") or []:
            tail.append(f"- `{run['command']}` → exit {run['exit']} ({run['duration_ms']} ms)")
        if entry.get("transcript"):
            tail.append(f"- transcript: `{entry['transcript']}`")
        tail.append("")
    return "\n".join(header + rows + tail) + "\n"


def write_report(shift: Shift) -> Path | None:
    if shift.integration is None:
        return None
    directory = shift.integration / "docs" / "self-build"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"RUN-{shift.date}.md"
    path.write_text(_report_text(shift), encoding="utf-8")
    return path


def commit_report(shift: Shift) -> None:
    """Commit the report and the shared log snapshot, only when they changed."""
    path = write_report(shift)
    if path is None or shift.integration is None:
        return
    targets = [path]
    shared = sync_night_log(shift)
    if shared is not None:
        targets.append(shared)
    _git(shift.integration, "add", *[str(target) for target in targets])
    staged = _git(shift.integration, "diff", "--cached", "--quiet")
    if staged.returncode == 0:
        return
    result = _git(
        shift.integration,
        "commit",
        "-m",
        f"Record the {shift.date} self-build run",
        "-m",
        "The report and the shared shift log are the audit trail for an unattended shift.",
    )
    if result.returncode != 0:
        _journal(
            shift,
            {
                "event": "report_commit_failed",
                "reason": (result.stderr or result.stdout).strip()[:500],
            },
        )


# --------------------------------------------------------------------------
# Attempting one item
# --------------------------------------------------------------------------
def attempt_item(shift: Shift, item: dict[str, Any]) -> dict[str, Any]:
    """propose -> apply -> rails -> accept -> review -> commit -> merge."""
    assert shift.agent is not None
    result: dict[str, Any] = {
        "id": item["id"],
        "title": item["title"],
        "outcome": "blocked",
        "reason": "",
        "attempts": [],
        "acceptance": [],
        "transcript": None,
        "branch": "",
        "state": "proposed",
        "transitions": [],
    }
    _journal(shift, {"event": "item_start", "id": item["id"], "title": item["title"]})
    _transition(shift, result, "proposed", "item selected from the measured backlog")
    try:
        worktree = make_item_worktree(shift, item)
    except SelfBuildError as exc:
        result["reason"] = str(exc)
        _transition(shift, result, "blocked", "could not create the item worktree")
        _journal(shift, {"event": "item_worktree_failed", "id": item["id"], "reason": str(exc)})
        return result
    _transition(shift, result, "planned", "item branch and plan worktree are ready")
    result["branch"] = shift.branches[item["id"]]

    feedback = ""
    try:
        for provider in shift.settings["proposers"]:
            known = offload_mod.providers(shift.cfg).get(provider)
            if known is None or shutil.which(known.binary) is None:
                result["attempts"].append({"provider": provider, "skipped": "not installed"})
                continue
            for attempt in range(1, shift.settings["attempts_per_provider"] + 1):
                if shift.state.handoffs >= shift.budget.max_handoffs:
                    result["outcome"] = "blocked"
                    result["reason"] = (
                        "handoff budget spent: "
                        f"{shift.state.handoffs} of {shift.budget.max_handoffs}"
                    )
                    shift.stop.set()
                    _transition(shift, result, "blocked", result["reason"])
                    _journal(
                        shift,
                        {
                            "event": "budget_stop",
                            "id": item["id"],
                            "reason": result["reason"],
                        },
                    )
                    return result
                if shift.stop.is_set():
                    result["outcome"] = "stopped"
                    result["reason"] = "the shift's stop flag was set"
                    _transition(shift, result, "blocked", result["reason"])
                    return result
                _transition(
                    shift,
                    result,
                    "handed_off",
                    f"{provider} attempt {attempt}",
                )
                _journal(
                    shift,
                    {
                        "event": "handoff",
                        "id": item["id"],
                        "provider": provider,
                        "attempt": attempt,
                    },
                )
                file_contract = known.proposal == "file"
                prompt = (
                    build_file_prompt(shift, item, worktree, feedback)
                    if file_contract
                    else build_prompt(shift, item, worktree, feedback)
                )
                outcome = shift.agent(provider, prompt, worktree, shift.stop)
                result["transcript"] = outcome.get("transcript")
                if outcome.get("ran"):
                    # A refused run (cap, missing key) spent no quota, so it must
                    # not spend the handoff budget either.
                    shift.state.handoffs += 1
                if not outcome.get("ok"):
                    feedback = f"{provider} did not complete: {outcome.get('reason')}"
                    result["attempts"].append(
                        {"provider": provider, "attempt": attempt, "ok": False, "reason": feedback}
                    )
                    _journal(
                        shift,
                        {
                            "event": "handoff_failed",
                            "id": item["id"],
                            "provider": provider,
                            "reason": str(outcome.get("reason"))[:400],
                        },
                    )
                    continue
                reply = str(outcome.get("stdout") or "")
                if file_contract:
                    files, problem = extract_files(reply, item.get("files") or [])
                    diff = synthesize_patch(worktree, files) if files else ""
                    if not diff:
                        append_night_note(
                            shift,
                            "proposer",
                            provider,
                            extract_notes(reply)
                            or problem
                            or f"returned no usable file content for {item['id']}",
                        )
                        feedback = problem or (
                            "the reply contained no ```file block with allowed content"
                        )
                        result["attempts"].append(
                            {
                                "provider": provider,
                                "attempt": attempt,
                                "ok": False,
                                "reason": feedback,
                            }
                        )
                        continue
                    _journal(
                        shift,
                        {
                            "event": "proposal_synthesized",
                            "id": item["id"],
                            "provider": provider,
                            "files": sorted(files),
                            "lines": len(diff.splitlines()),
                        },
                    )
                else:
                    diff = extract_diff(reply)
                    if not diff:
                        append_night_note(
                            shift,
                            "proposer",
                            provider,
                            extract_notes(reply) or f"returned no diff for {item['id']}",
                        )
                        feedback = "the reply contained no ```diff block"
                        result["attempts"].append(
                            {
                                "provider": provider,
                                "attempt": attempt,
                                "ok": False,
                                "reason": feedback,
                            }
                        )
                        continue
                    # The file contract is bounded by extract_files; a diff is
                    # bounded here, before anything is applied or executed.
                    outside = paths_outside(
                        diff, [*(item.get("files") or []), *(item.get("new_files") or [])]
                    )
                    if outside:
                        feedback = (
                            "the diff touches paths outside the item's files: "
                            + ", ".join(outside[:8])
                        )
                        append_night_note(shift, "proposer", provider, feedback)
                        result["attempts"].append(
                            {
                                "provider": provider,
                                "attempt": attempt,
                                "ok": False,
                                "reason": feedback,
                            }
                        )
                        _journal(
                            shift,
                            {
                                "event": "proposal_outside_files",
                                "id": item["id"],
                                "provider": provider,
                                "paths": outside[:8],
                            },
                        )
                        continue
                append_night_note(
                    shift,
                    "proposer",
                    provider,
                    extract_notes(reply)
                    or f"proposed a {len(diff.splitlines())}-line diff for {item['id']}",
                )
                applied, why = apply_diff(worktree, diff)
                if not applied:
                    feedback = why
                    result["attempts"].append(
                        {"provider": provider, "attempt": attempt, "ok": False, "reason": why}
                    )
                    reset_worktree(worktree)
                    continue
                _transition(shift, result, "applied", "patch applied by Faraday")

                verdict = stage_and_judge(shift, worktree)
                if not verdict.ok and rails.only_size_limits(verdict):
                    # Oversize output is a model-formatting failure, not an escape
                    # attempt. Give the next attempt the measured limit instead of
                    # quarantining the item on its first reply.
                    reset_worktree(worktree)
                    feedback = (
                        "the proposal exceeded the patch budget: "
                        + "; ".join(verdict.reasons)
                        + ". Return a smaller complete patch within the limits."
                    )
                    append_night_note(
                        shift,
                        "system",
                        "rails",
                        f"{item['id']} exceeded the size budget; retrying with a smaller patch",
                    )
                    _journal(
                        shift,
                        {
                            "event": "size_retry",
                            "id": item["id"],
                            "provider": provider,
                            "attempt": attempt,
                            "reasons": list(verdict.reasons),
                        },
                    )
                    result["attempts"].append(
                        {"provider": provider, "attempt": attempt, "ok": False, "reason": feedback}
                    )
                    continue
                if not verdict.ok:
                    # A rail is a policy decision, not a hint: stop this item.
                    reset_worktree(worktree)
                    result["outcome"] = "rejected"
                    result["reason"] = "rails: " + "; ".join(verdict.reasons)
                    _transition(shift, result, "rejected", result["reason"])
                    append_night_note(
                        shift,
                        "system",
                        "rails",
                        f"quarantined {item['id']}: " + "; ".join(verdict.reasons),
                    )
                    _journal(
                        shift,
                        {
                            "event": "rails_rejected",
                            "id": item["id"],
                            "reasons": list(verdict.reasons),
                        },
                    )
                    queued = needs_owner_mod.record(
                        shift.cfg,
                        title=f"Self-build item {item['id']} tripped the rails",
                        detail="; ".join(verdict.reasons)[:1500],
                        kind="self_build_rail",
                        source=item["id"],
                    )
                    delivered = _say(
                        shift,
                        f"Rail tripped on {item['id']}: {verdict.reasons[0]}\n"
                        "Item quarantined; nothing merged.",
                    ) and bool(getattr(shift.notifier, "delivers", True))
                    if delivered:
                        needs_owner_mod.mark_notified(shift.cfg, queued["item"]["id"])
                    result["attempts"].append(
                        {"provider": provider, "attempt": attempt, "ok": False, "reason": "rails"}
                    )
                    return result

                accepted = run_acceptance(shift, worktree, item)
                result["acceptance"] = accepted["runs"]
                if accepted["ok"]:
                    _transition(shift, result, "verified", accepted["reason"])
                if not accepted["ok"]:
                    reset_worktree(worktree)
                    failure = accepted["reason"] + "\n" + "\n".join(
                        run["tail"][-1200:] for run in accepted["runs"] if run["exit"] != 0
                    )
                    append_night_note(
                        shift,
                        "system",
                        "acceptance",
                        f"{item['id']} failed acceptance: {accepted['reason']}",
                    )
                    feedback = failure
                    result["attempts"].append(
                        {
                            "provider": provider,
                            "attempt": attempt,
                            "ok": False,
                            "reason": accepted["reason"],
                        }
                    )
                    _journal(
                        shift,
                        {
                            "event": "acceptance_failed",
                            "id": item["id"],
                            "provider": provider,
                            "reason": accepted["reason"],
                        },
                    )
                    continue

                # Commit on the item branch before the review: an unapproved
                # patch must remain inspectable, and must not reach the night's
                # integration branch.
                _git(worktree, "add", "-A")
                commit = _git(
                    worktree,
                    "commit",
                    "-m",
                    str(item["title"]),
                    "-m",
                    f"{string_or(item.get('why'), 'Closes a measured gap.')}\n\n"
                    f"Plan: docs/self-build/plans/{item['id']}.md",
                )
                if commit.returncode != 0:
                    result["outcome"] = "rejected"
                    result["reason"] = (
                        "commit refused: " + (commit.stderr or commit.stdout).strip()[:500]
                    )
                    _transition(shift, result, "rejected", result["reason"])
                    return result

                reviewers = _reviewers_for(shift, provider)
                if not reviewers:
                    result["outcome"] = "blocked"
                    result["reason"] = (
                        "unreviewed: no independent reviewer was available; the commit stays on "
                        f"{result['branch']} and is not merged"
                    )
                    _transition(shift, result, "blocked", result["reason"])
                    _say(
                        shift,
                        f"{item['id']} passed every gate but had no second opinion. "
                        f"Left unmerged on {result['branch']}.",
                    )
                    return result
                reviewer_name = ""
                review_text = ""
                approved = False
                why_review = ""
                for candidate in reviewers:
                    review = shift.agent(
                        candidate,
                        review_prompt(item, diff, read_night_log(shift, LOG_REVIEW_CHARS)),
                        worktree,
                        shift.stop,
                    )
                    if review.get("ran") is False:
                        # Out of quota or missing a key is not a verdict; try the
                        # next reviewer rather than merging without a second look.
                        _journal(
                            shift,
                            {
                                "event": "review_unavailable",
                                "id": item["id"],
                                "reviewer": candidate,
                                "reason": str(review.get("reason") or "")[:300],
                            },
                        )
                        continue
                    reviewer_name = candidate
                    review_text = str(review.get("stdout") or "")
                    approved, why_review = parse_verdict(review_text)
                    note = extract_notes(review_text)
                    append_night_note(
                        shift,
                        "reviewer",
                        candidate,
                        ("APPROVED: " if approved else "REJECTED: ")
                        + why_review
                        + (f" | {note}" if note else ""),
                    )
                    _journal(
                        shift,
                        {
                            "event": "review",
                            "id": item["id"],
                            "reviewer": candidate,
                            "approved": approved,
                            "reason": why_review[:300],
                        },
                    )
                    break
                if not reviewer_name:
                    result["outcome"] = "blocked"
                    result["reason"] = (
                        "unreviewed: no independent reviewer completed (tried: "
                        + ", ".join(reviewers)
                        + f"); the commit stays on {result['branch']} and is not merged"
                    )
                    _transition(shift, result, "blocked", result["reason"])
                    _say(
                        shift,
                        f"{item['id']} passed every gate but had no second opinion. "
                        f"Left unmerged on {result['branch']}.",
                    )
                    return result
                if not approved:
                    result["outcome"] = "rejected"
                    result["reason"] = f"reviewer {reviewer_name}: {why_review}"
                    _transition(shift, result, "rejected", result["reason"])
                    _say(
                        shift,
                        f"{item['id']} rejected by {reviewer_name}: {why_review[:200]}",
                    )
                    return result

                if shift.integration is None:
                    raise SelfBuildError("no integration worktree")
                merge = _git(
                    shift.integration,
                    "merge",
                    "--no-ff",
                    result["branch"],
                    "-m",
                    f"Land {item['id']}: {item['title']}",
                )
                if merge.returncode != 0:
                    _git(shift.integration, "merge", "--abort")
                    result["outcome"] = "rejected"
                    result["reason"] = (
                        "merge conflicted: " + (merge.stderr or merge.stdout).strip()[:400]
                    )
                    _transition(shift, result, "rejected", result["reason"])
                    return result

                result["outcome"] = "landed"
                result["reason"] = (
                    f"accepted by {provider}, reviewed by {reviewer_name}, merged into {shift.branch}"
                )
                _transition(shift, result, "landed", result["reason"])
                shift.state.landed += 1
                _journal(
                    shift,
                    {"event": "landed", "id": item["id"], "branch": result["branch"]},
                )
                _say(
                    shift,
                    f"Landed {item['id']}: {item['title']}\n"
                    f"{len(result['acceptance'])} gate command(s) passed; "
                    f"merged into {shift.branch}.",
                )
                return result

        result["outcome"] = "blocked"
        result["reason"] = feedback or "every proposer failed without a patch"
        _transition(shift, result, "blocked", result["reason"])
        append_night_note(
            shift,
            "system",
            "blocked",
            f"{item['id']}: {result['reason'][:500]}",
        )
        _journal(shift, {"event": "item_blocked", "id": item["id"], "reason": result["reason"][:400]})
        needs_owner_mod.record(
            shift.cfg,
            title=f"Self-build item {item['id']} is blocked",
            detail=result["reason"][:1500],
            kind="self_build_blocked",
            source=item["id"],
        )
        _say(shift, f"{item['id']} blocked: {result['reason'][:250]}")
        return result
    finally:
        discard_worktree(shift, worktree)


# --------------------------------------------------------------------------
# The shift
# --------------------------------------------------------------------------
def wait_for_quota(shift: Shift) -> float:
    """Wait for a new UTC day when the offload cap is spent, within a bound.

    The cap is a spend guard, not a failure: the honest response is to wait for
    the window it names, not to raise it. Waiting is excluded from the working
    budget, so a shift that waits still gets the hours it was promised.
    """
    spend = offload_mod.usage(shift.cfg)
    cap = int(spend.get("daily_cap") or 0)
    used = int(spend.get("runs") or 0)
    if not cap or used < cap:
        return 0.0
    fallback = local_proposer(shift)
    if fallback:
        append_night_note(
            shift,
            "system",
            "quota",
            f"{used}/{cap} free-CLI runs used today; continuing on {fallback}, "
            "which has no daily cap.",
        )
        _journal(
            shift,
            {"event": "quota_fallback", "provider": fallback, "runs": used, "cap": cap},
        )
        commit_report(shift)
        return 0.0
    wait_s = seconds_to_quota_reset(datetime.now(UTC))
    if wait_s > float(shift.settings["max_quota_wait_hours"]) * 3600.0:
        append_night_note(
            shift,
            "system",
            "quota",
            f"{used}/{cap} runs used; reset is {wait_s / 3600:.1f}h away, beyond the wait limit",
        )
        return 0.0
    resumes = datetime.fromtimestamp(time.time() + wait_s, UTC).astimezone()
    append_night_note(
        shift,
        "system",
        "quota",
        f"{used}/{cap} runs used today; waiting until {resumes:%H:%M %Z} for a new UTC day.",
    )
    _say(
        shift,
        f"Provider quota is spent ({used}/{cap}). The night shift waits until "
        f"{resumes:%H:%M %Z}, then continues with its full working budget.",
    )
    # Put the wait on the branch now, so the owner sees the state without waiting
    # for the shift to end.
    commit_report(shift)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        # Check the kill files before sleeping, so a stop is honoured on the next
        # tick instead of after it.
        named = _stop_files(shift)
        if named:
            shift.stop.set()
            append_night_note(
                shift,
                "system",
                "quota",
                f"Stop file {Path(named).name} ended the quota wait; no handoff was made.",
            )
            _journal(
                shift,
                {"event": "quota_wait_stopped", "reason": "stop file", "path": named},
            )
            commit_report(shift)
            return 0.0
        if shift.stop.wait(min(5.0, max(0.05, deadline - time.monotonic()))):
            append_night_note(
                shift,
                "system",
                "quota",
                "Stop requested during the quota wait; no handoff was made.",
            )
            _journal(shift, {"event": "quota_wait_stopped", "reason": "stop event"})
            commit_report(shift)
            return 0.0
    shift.budget = replace(
        shift.budget, started=shift.budget.started + timedelta(seconds=wait_s)
    )
    append_night_note(
        shift,
        "system",
        "quota",
        "Quota window reset; the shift resumes and re-checks every rail before its first handoff.",
    )
    _journal(shift, {"event": "quota_reset", "waited_s": int(wait_s)})
    commit_report(shift)
    return wait_s


def preflight(shift: Shift) -> dict[str, Any]:
    """Baseline gates on main, provider inventory, and one real text."""
    # Preflight measures the baseline; it must not edit the checkout it is measuring.
    baseline = run_acceptance(shift, shift.root, {"acceptance": []}, fix_lint=False)
    report: dict[str, Any] = {
        "baseline": baseline,
        "providers": {},
        "delivered": False,
    }
    for name in shift.settings["proposers"] + shift.settings["reviewers"]:
        try:
            provider = offload_mod.providers(shift.cfg).get(name)
        except Exception:  # noqa: BLE001 - the report names an unreadable provider
            provider = None
        report["providers"][name] = {
            "configured": provider is not None,
            "installed": bool(provider and shutil.which(provider.binary)),
            "read_only": bool(provider and provider.read_only),
            "family": provider.family if provider else "",
        }
    usable = [
        name
        for name, entry in report["providers"].items()
        if entry["configured"] and entry["installed"] and entry["read_only"]
    ]
    report["usable"] = usable
    if shift.notifier is not None:
        report["delivered"] = _say(
            shift,
            f"Faraday night shift starting.\nBranch: {shift.branch}\n"
            f"Budget: {shift.budget.minutes:.0f} min, {shift.budget.max_handoffs} handoffs, "
            f"{shift.budget.max_items} item(s).\n"
            f"Stop: create {config_mod.data_dir(shift.cfg)}/NIGHTSHIFT_STOP",
        )
    return report


def run_shift(
    cfg: dict[str, Any],
    *,
    root: str | Path | None = None,
    hours: float | None = None,
    max_items: int | None = None,
    dry_run: bool = False,
    no_commit: bool = False,
    do_preflight: bool = True,
    base_ref: str | None = None,
    agent: AgentCall | None = None,
    notifier: Any | None = None,
    items: Sequence[dict[str, Any]] | None = None,
    acceptance_defaults: Sequence[Sequence[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one night. A normal shift writes only on its branch; `no_commit`
    writes only a plan under the data dir and never touches git."""
    config = settings(cfg)
    if not config["enabled"]:
        return {
            "ok": True,
            "skipped": "self_build.enabled is false",
            "reason": "self_build.enabled is false; no shift was started",
            "selected": [],
            "results": [],
            "landed": 0,
        }
    base_dir = Path(root) if root else config_mod.REPO_ROOT
    moment = now or datetime.now(UTC)
    date = moment.strftime("%Y-%m-%d")
    budget = rails.Budget(
        minutes=float(hours if hours is not None else config["work_hours"]) * 60.0,
        max_handoffs=config["max_handoffs"],
        max_items=int(max_items if max_items is not None else config["max_items"]),
        max_consecutive_failures=config["max_consecutive_failures"],
        max_gpu_c=config["max_gpu_c"],
        min_disk_free_pct=config["min_disk_free_pct"],
        started=moment,
    )
    branch = f"{config['branch_prefix']}/night-{date}"
    scan_ref = base_ref
    if scan_ref is None:
        # The first shift of a night has no integration branch yet. HEAD is still
        # a real baseline, and an empty set here made every committed seed look
        # new. Staged and untracked files are included below because the tests
        # for SB-002 and SB-003 were added to the checkout before they were
        # committed.
        scan_ref = branch if _git_ok(base_dir, "rev-parse", "--verify", branch)[0] else "HEAD"
    existing = _paths_at(base_dir, scan_ref) | _checkout_paths(base_dir)
    scan_payload = gaps_mod.scan(cfg, root=base_dir)
    seeds = load_seeds(base_dir)
    selected = (
        list(items)
        if items is not None
        else select_items(
            scan_payload, seeds, limit=budget.max_items, existing=existing
        )
    )
    payload: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "date": date,
        "selected": [
            {"id": item["id"], "title": item["title"], "score": item.get("score"), "files": item["files"]}
            for item in selected
        ],
        "backlog": scan_payload["counts"],
    }
    if dry_run:
        payload["reason"] = "dry_run: nothing was written, run or committed"
        return payload

    if no_commit:
        # A bounded planning pass: read the measured backlog, choose the night's
        # items and write their plans under Faraday's data dir. No worktree, no
        # branch, no index, no commit. This is the unit's production mode.
        plans_dir = config_mod.data_dir(cfg) / "logs"
        plans_dir.mkdir(parents=True, exist_ok=True)
        plan_path = plans_dir / f"NIGHT-{date}-PLAN.md"
        sections = [
            f"# Night shift plan — {date}",
            "",
            f"Backlog candidates: {scan_payload['counts']['candidates']}",
            f"Selected: {len(selected)}",
            "",
        ]
        for chosen in selected:
            sections.append(f"## {chosen['id']} — {chosen['title']}")
            sections.append("")
            sections.append(chosen.get("plan") or render_plan(chosen))
            sections.append("")
        plan_path.write_text("\n".join(sections), encoding="utf-8")
        payload.update(
            {
                "mode": "no_commit",
                "plan_path": str(plan_path),
                "plans": [
                    {"id": chosen["id"], "title": chosen["title"], "files": chosen["files"]}
                    for chosen in selected
                ],
                "reason": (
                    "no_commit: selected and planned; nothing was staged, committed, "
                    "branched or checked out"
                ),
            }
        )
        return payload

    shift = Shift(
        root=base_dir,
        branch=branch,
        date=date,
        settings=config,
        budget=budget,
        limits=rails.Limits(max_files=config["max_files"], max_lines=config["max_lines"]),
        cfg=cfg,
        agent=agent or default_agent(cfg),
        notifier=notifier,
        acceptance_defaults=[
            list(command) for command in (acceptance_defaults if acceptance_defaults is not None else default_acceptance())
        ],
    )
    shift.journal = config_mod.data_dir(cfg) / "logs" / "self_build.jsonl"
    _journal(
        shift,
        {
            "event": "shift_planned",
            "branch": branch,
            "items": [item["id"] for item in selected],
            "candidates": scan_payload["counts"]["candidates"],
        },
    )
    payload["branch"] = branch
    payload["results"] = []
    payload["journal"] = str(shift.journal)

    if shift.notifier is None:
        shift.notifier = build_notifier(cfg)
    if shift.integration is None:
        shift.integration = ensure_integration(
            base_dir,
            branch,
            base_dir / config["worktrees"] / f"night-{date}",
            base=base_ref,
        )
    # Plans, the backlog and the shared log live on the night's branch, never on main.
    docs = shift.integration / "docs" / "self-build"
    (docs / "plans").mkdir(parents=True, exist_ok=True)
    shift.night_log = config_mod.data_dir(cfg) / "logs" / f"NIGHT-{date}.md"
    start_night_log(shift, selected)
    sync_night_log(shift)
    (docs / "BACKLOG.md").write_text(gaps_mod.render_backlog(scan_payload), encoding="utf-8")
    for item in selected:
        (docs / "plans" / f"{item['id']}.md").write_text(
            item.get("plan") or render_plan(item), encoding="utf-8"
        )
    _git(shift.integration, "add", str(docs))
    _git(
        shift.integration,
        "commit",
        "-m",
        f"Record the {date} self-build plans and shift log",
        "-m",
        "Plans are written before any handoff so the shift is reviewable after the fact.",
    )

    if do_preflight:
        payload["preflight"] = preflight(shift)
        if not payload["preflight"]["baseline"]["ok"]:
            _say(shift, "Night shift aborted: the baseline gates fail on main. Nothing attempted.")
            payload["ok"] = False
            payload["reason"] = "baseline failed: " + payload["preflight"]["baseline"]["reason"]
            commit_report(shift)
            return payload

    if config["wait_for_quota"]:
        waited = wait_for_quota(shift)
        if waited:
            payload["waited_s"] = int(waited)
    heartbeat = threading.Thread(target=_heartbeat, args=(shift,), daemon=True)
    heartbeat.start()
    try:
        for item in selected:
            named = _stop_files(shift)
            if named:
                payload["stopped"] = f"stop file: {Path(named).name}"
                _journal(shift, {"event": "stop_file", "path": named})
                shift.stop.set()
                break
            measured = _measured_stop(shift)
            if measured:
                _journal(shift, {"event": "budget_stop", "reason": measured})
                payload["stopped"] = measured
                shift.stop.set()
                break
            if shift.stop.is_set():
                break
            try:
                result = attempt_item(shift, item)
            except Exception as exc:  # noqa: BLE001 - one broken item must not end the night
                result = {
                    "id": item["id"],
                    "title": item["title"],
                    "outcome": "blocked",
                    "reason": f"runner error: {type(exc).__name__}: {exc}",
                    "attempts": [],
                    "acceptance": [],
                    "transcript": None,
                    "branch": shift.branches.get(item["id"], ""),
                    "state": "blocked",
                    "transitions": [
                        {"state": "blocked", "detail": "runner error before a result"}
                    ],
                }
                _journal(
                    shift,
                    {"event": "item_error", "id": item["id"], "reason": result["reason"][:400]},
                )
            shift.state.results.append(result)
            payload["results"].append(
                {
                    "id": result["id"],
                    "outcome": result["outcome"],
                    "state": result.get("state"),
                    "transitions": result.get("transitions", []),
                    "reason": result["reason"],
                    "branch": result["branch"],
                }
            )
            if result["outcome"] != "landed":
                shift.state.consecutive_failures += 1
            else:
                shift.state.consecutive_failures = 0
            commit_report(shift)
            _journal(shift, {"event": "item_end", "id": result["id"], "outcome": result["outcome"]})
            named = _stop_files(shift)
            if named:
                payload["stopped"] = f"stop file: {Path(named).name}"
                _journal(shift, {"event": "stop_file", "path": named})
                shift.stop.set()
                break
            reason = _measured_stop(shift)
            if reason:
                _journal(shift, {"event": "budget_stop", "reason": reason})
                payload["stopped"] = reason
                break
        # Each item's worktree is disposable; the branch is the record.
        for path in (base_dir / config["worktrees"]).glob("item-*"):
            if not config["keep_worktrees"]:
                _git(base_dir, "worktree", "remove", "--force", str(path))
                shutil.rmtree(path, ignore_errors=True)
    finally:
        shift.stop.set()
        heartbeat.join(timeout=2)
        commit_report(shift)

    payload["landed"] = shift.state.landed
    payload["handoffs"] = shift.state.handoffs
    payload["report"] = str(shift.integration / "docs" / "self-build" / f"RUN-{date}.md")
    payload["night_log"] = str(shift.night_log) if shift.night_log else None
    summary = (
        f"Faraday night shift finished.\n"
        f"Branch: {branch}\n"
        f"Landed {shift.state.landed} of {len(selected)} item(s); "
        f"{shift.state.handoffs} handoff(s).\n"
        + (
            "Nothing landed: see the report for why.\n"
            if not shift.state.landed
            else ""
        )
        + (f"\nStopped: {payload['stopped']}" if payload.get("stopped") else "")
        + f"\nReview: docs/self-build/RUN-{date}.md on that branch. Nothing was pushed."
    )
    append_night_note(shift, "system", "shift", summary.replace("\n", " "))
    # The branch copy must be the whole log, including how the shift ended.
    commit_report(shift)
    _say(shift, summary)
    _journal(
        shift,
        {
            "event": "shift_end",
            "landed": shift.state.landed,
            "handoffs": shift.state.handoffs,
            "results": len(shift.state.results),
        },
    )
    payload["summary"] = summary
    return payload
