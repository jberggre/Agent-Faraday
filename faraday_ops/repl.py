"""`faraday` — the interactive terminal screen.

A REPL, not a second agent loop. Plain text becomes one delegated turn through
the same router and `offload` runner the daemon uses; slash commands are the
operator surface over modules that already exist (`daemon`, `sprint`, `desktop`,
`offload`, `modelgen`, `photogen`). There is no `execute_code`: a turn that needs
code gets it back as an artifact and it re-enters `verifier_gate` like any other
answer.

The status bar and the dashboard header read the same `state_view.snapshot`, so
the two surfaces cannot disagree about VRAM, the lease or the routes.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from . import authwatch as authwatch_mod
from . import compact as compact_mod
from . import config as config_mod
from . import costing as costing_mod
from . import custom_commands as custom_commands_mod
from . import history as history_mod
from . import hooks as hooks_mod
from . import memoryfiles as memoryfiles_mod
from . import offload as offload_mod
from . import router as router_mod
from . import session as session_mod
from . import state_view as state_view_mod
from . import units as units_mod
from . import verbosity as verbosity_mod
from . import plugin_api

PROMPT = "faraday> "
HELP = """commands
  /mode [plan|build]        toggle or set the mode (read-only vs mutate)
  /perms [smart|manual|yolo] approval tier for this session
  /allow [rule ...]         let a matching target skip the ask; kind:substring
  /deny [rule ...]          refuse a matching target before any tier
  /model [alias]            show or pin the route
  /status                   the snapshot the status bar is built from
  /cost                     tokens this session; cost only if pricing is set
  /skills                   procedural skills on disk
  /journey                  the journal, oldest first
  /memory [search Q | show NAME | set NAME TEXT | append NAME TEXT]
  /compact                  compact this session now; the summary is a lineage row
  /agent [name]             which roster budget compaction uses (16k/64k)
  /session                  this session's id, turns and persistence path
  /sessions [n]             recent saved sessions
  /undo                     restore the last turn's checkpoint
  /rewind [n|id]            files and turns back to one checkpoint; bare lists
  /retry <prompt>           checkpoint, then walk the waterfall
  /diff [--staged] [path]   review what changed; --stat for the summary
  /shadow [need]            the routing plan a live turn would use; no calls
  /delegate <provider> <task>  run one turn in a transient user unit
  /desktop [status|grant [min] reason|revoke]  owner desktop grant status & control
  /drive <goal>             supervised desktop driving, inside an owner grant
  /clear                    clear the screen like a terminal window
  /action <name>            run a DESKTOP_ACTIONS.md playbook
  /cad <reference>          parametric CAD: trace -> OpenSCAD -> gated STL
  /mission [status|plan|run]  bounded self-build mission: status, candidates, conduct
  /nebula [on|off|buddy|vesper]  the art column beside the console (off by default)
  /dash                     how to open the workbench or app (faraday app)
  /help, /quit
Anything else is one delegated turn."""

# How `--exec` / `-p` reports a scripted line: the answer alone, one JSON
# object, or JSON lines (each provider chunk, then the same final object).
EXEC_FORMATS = ("text", "json", "stream")
# The local roster agent, reached through `runner` (Ollama /api/chat). It is a
# route, not an offload provider: it answers one prompt with the shipped HTTP
# adapter, which is also the only adapter that reports tokens.
LOCAL_ROUTE = "local"


def _read_stdin() -> str:
    """`--exec -` / `-p -`: the prompt is the whole of stdin."""
    return sys.stdin.read()

Approver = Callable[[session_mod.Decision, str], bool]


def command_policy(
    state: ReplState, command: str, args: list[str]
) -> tuple[str, str] | None:
    """The `(kind, target)` a slash command must clear, or None if it is a read.

    Deliberately explicit: adding a command that writes is a policy decision,
    not an omission someone discovers after the fact. `/action` is read-only as
    implemented (it lists and prints a playbook; it does not run one), and
    `/diff` only reads git, so both are absent. `/model`, `/agent`, `/mode`,
    `/perms`, `/allow` and `/deny` change session choices only; a rule is still
    bounded by the code deny list and by plan mode.
    """
    target = " ".join(args).strip()
    if command == "/undo":
        return "write", state.cwd
    if command == "/rewind" and args:
        return "write", state.cwd
    if command == "/retry" and args:
        return "write", target
    if command == "/delegate" and len(args) >= 2:
        return "shell", target
    if command == "/drive" and args:
        return "shell", target
    if command == "/desktop":
        verb = args[0].lower() if args else "status"
        if verb in ("grant", "revoke"):
            return "shell", target
        return None
    if command == "/cad" and args:
        return "write", target
    if command == "/compact":
        return "write", f"compaction row for {state.session_id}"
    if command == "/memory":
        verb = args[0].lower() if args else ""
        if verb in ("set", "append") and len(args) >= 2:
            return "write", target
        return None
    if command == "/mission":
        if args and args[0].lower() == "run":
            return "shell", target
        return None
    return None


def _policy_gate(
    state: ReplState,
    kind: str,
    target: str,
    *,
    action: str,
    approve: Approver | None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Ask `Session.check`, and turn ask/deny into a refusal before any work.

    The decision is returned even when it permits the action so the UI can show
    which rule applied. `approve` is the only way an `ask` becomes a yes; with
    no approver (a scripted `--exec`, a daemon) the answer is no.
    """
    decision = state.session.check(kind, target)
    record: dict[str, Any] = {
        **decision.as_dict(),
        "kind": kind,
        "target": target,
        "action": action,
    }
    if not decision.allowed:
        return (
            {
                "ok": False,
                "output": f"refused {action}: {decision.reason} [rule {decision.rule}]",
                "exit": False,
                "policy": record,
            },
            record,
        )
    if decision.ask:
        if approve is None:
            return (
                {
                    "ok": False,
                    "output": (
                        f"approval required {action}: {decision.reason} "
                        f"[rule {decision.rule}]; no approver is attached, so nothing ran"
                    ),
                    "exit": False,
                    "policy": record,
                },
                record,
            )
        try:
            allowed = bool(approve(decision, action))
        except Exception as exc:  # noqa: BLE001 - a prompt that fails is a no
            allowed = False
            record["approver_error"] = f"{type(exc).__name__}: {exc}"
        record["approved"] = allowed
        if not allowed:
            return (
                {
                    "ok": False,
                    "output": f"declined {action}: {decision.reason} [rule {decision.rule}]",
                    "exit": False,
                    "policy": record,
                },
                record,
            )
    return None, record


@dataclass
class ReplState:
    cfg: dict[str, Any]
    session: session_mod.Session = field(default_factory=session_mod.Session)
    cwd: str = "."
    history: list[str] = field(default_factory=list)
    # When set, every submitted line is appended here as well. The line REPL and
    # the console set it from the harness home; a test or a scripted run leaves
    # it None so nothing is recorded behind the owner's back.
    history_file: Path | None = None
    out: TextIO = sys.stdout
    # The conversation that compaction works on. Delegation is still stateless
    # in the provider; this is the context the REPL chooses to send.
    transcript: list[dict[str, Any]] = field(default_factory=list)
    agent: str = "architect"
    last_compaction: dict[str, Any] = field(default_factory=dict)
    # Persistence is a record beside the transcript, not a second state store:
    # the record carries the conversation and presentation choices; leases and
    # live daemon state are deliberately absent.
    session_id: str = field(default_factory=session_mod.new_session_id)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    prior_steps: int = 0
    resumed: bool = False
    forked_from: str = ""
    persist: bool = True
    last_save: dict[str, Any] = field(default_factory=dict)
    # The decision for the line just handled, if it was a policy-checked
    # command. `handle` attaches it to the result; it is not persisted.
    last_policy: dict[str, Any] | None = None
    # Hook messages for the line just handled; `handle` attaches them to the
    # result so each surface can show them without touching the answer itself.
    last_hooks: list[str] = field(default_factory=list)
    # Tokens this session spent, per turn and per route; persisted with the
    # record so a resume or fork continues the total instead of restarting it.
    usage: dict[str, Any] = field(default_factory=dict)
    # Set by the console's cancel; `turn` hands it to `offload.run`, which kills
    # the provider's process group. The console clears it before each line.
    cancel: threading.Event = field(default_factory=threading.Event)

    def snapshot(self) -> state_view_mod.Snapshot:
        return state_view_mod.snapshot(
            self.cfg,
            persona=self.session.persona,
            mode=self.session.mode.upper(),
            perms=self.session.perms.upper(),
            route=self.session.provider or None,
        )

    def say(self, text: str = "") -> None:
        print(text, file=self.out)


def session_record(state: ReplState) -> dict[str, Any]:
    # A resumed save rewrites the record, so anything the loader reads has to be
    # written back here or it survives only until the first turn.
    record: dict[str, Any] = {
        "id": state.session_id,
        "created_at": state.created_at,
        "updated_at": datetime.now(UTC).isoformat(),
        "cwd": state.cwd,
        "agent": state.agent,
        "mode": state.session.mode,
        "perms": state.session.perms,
        "rules": {"allow": state.session.allow, "deny": state.session.deny},
        "provider": state.session.provider,
        "budget": {
            "steps": state.session.steps,
            "max_steps": state.session.max_steps,
            "prior_steps": state.prior_steps,
        },
        "last_compaction": state.last_compaction,
        "usage": state.usage,
        "transcript": state.transcript,
    }
    if state.forked_from:
        record["forked_from"] = state.forked_from
    return record


def save_session(state: ReplState) -> dict[str, Any]:
    """Persist the conversation; a full disk must not end the interactive turn."""
    if not state.persist:
        return {"ok": False, "id": state.session_id, "reason": "persistence disabled"}
    try:
        saved = session_mod.save_session(session_record(state))
    except (OSError, session_mod.SessionError) as exc:
        saved = {"ok": False, "id": state.session_id, "reason": str(exc)}
    state.last_save = saved
    return saved


def load_state(
    cfg: dict[str, Any],
    session_id: str,
    *,
    cwd: str | os.PathLike[str] | None = None,
    out: TextIO | None = None,
    provider: str = "",
) -> ReplState:
    """Rehydrate a saved conversation without restoring a lease or a budget spend.

    Steps are reported as `prior_steps` and a fresh step/runtime budget starts,
    so resuming does not replay turns against today's budget. GPU leases are
    process state and are never read from a session record.
    """
    wanted = session_id.strip().lower()
    if wanted in ("", "latest"):
        wanted = session_mod.latest_session()
    record = session_mod.load_session(wanted)
    saved_cwd = str(record.get("cwd") or "")
    chosen_cwd = str(cwd) if cwd else (saved_cwd if saved_cwd and Path(saved_cwd).is_dir() else os.getcwd())
    rules = record.get("rules") if isinstance(record.get("rules"), dict) else {}
    session = session_mod.Session(
        mode=str(record.get("mode") or "build"),
        perms=str(record.get("perms") or "smart"),
        provider=provider or str(record.get("provider") or ""),
        allow=list(rules.get("allow") or []),
        deny=list(rules.get("deny") or []),
    )
    state = ReplState(
        cfg=cfg,
        session=session,
        cwd=chosen_cwd,
        out=out or sys.stdout,
        transcript=list(record.get("transcript") or []),
        agent=str(record.get("agent") or "architect"),
        last_compaction=dict(record.get("last_compaction") or {}),
        usage=dict(record.get("usage") or {}) if isinstance(record.get("usage"), dict) else {},
        session_id=wanted,
        created_at=str(record.get("created_at") or datetime.now(UTC).isoformat()),
        prior_steps=int((record.get("budget") or {}).get("steps") or 0),
        resumed=True,
        forked_from=str(record.get("forked_from") or ""),
    )
    return state


def history_text(state: ReplState, limit: int = 20) -> str:
    """The prior turns a resuming screen should show, oldest first."""
    messages = [
        message
        for message in state.transcript
        if message.get("role") in ("user", "assistant") and str(message.get("content") or "").strip()
    ][-max(1, limit) :]
    blocks = []
    for message in messages:
        label = "YOU" if message.get("role") == "user" else "FARADAY"
        body = str(message.get("content") or "").strip()
        if len(body) > 4000:
            body = body[:4000] + "\n…"
        blocks.append(f"{label}\n{body}")
    return "\n\n".join(blocks)


def status_text(state: ReplState) -> str:
    snap = state.snapshot()
    lines = [state_view_mod.status_line(snap)]
    lines.append(f"session: {state.session_id}" + ("  (resumed)" if state.resumed else ""))
    if snap.lease:
        lines.append(
            f"lease: {snap.lease.get('owner')} until {snap.lease.get('expires')}"
            + (" (expired)" if snap.lease.get("expired") else "")
        )
    else:
        lines.append("lease: free")
    lines.append(f"steps: {state.session.steps}/{state.session.max_steps}")
    drift = snap.units
    if isinstance(drift, dict) and drift.get("ok") is False:
        lines.append(
            "units drift: "
            + json.dumps(
                {key: drift.get(key) for key in ("missing", "stale", "orphaned") if drift.get(key)}
            )
        )
    return "\n".join(lines)


def _know(cfg: dict[str, Any]):
    from . import knowledge as knowledge_mod

    return knowledge_mod.Knowledge()


def _rules(state: ReplState, verb: str, args: list[str]) -> dict[str, Any]:
    """`/allow` and `/deny`: this process's rules, not a persisted config edit.

    A rule is `kind:substring` or a bare substring. Deny is evaluated before
    allow, both after the code deny list and plan mode, so adding an allow rule
    cannot unlock what `session.DENY_RULES` refuses.
    """
    current = state.session.allow if verb == "allow" else state.session.deny
    if not args:
        return {
            "ok": True,
            "output": json.dumps(
                {
                    "allow": state.session.allow,
                    "deny": state.session.deny,
                    "usage": f"/{verb} [--clear] [kind:]substring",
                },
                indent=2,
            ),
            "exit": False,
        }
    if "--clear" in args:
        if len(args) > 1:
            return {
                "ok": False,
                "output": f"usage: /{verb} [--clear] [kind:]substring",
                "exit": False,
            }
        current.clear()
        return {"ok": True, "output": f"cleared /{verb} rules", "exit": False}
    try:
        wanted = session_mod.normalize_rules(args)
    except session_mod.SessionError as exc:
        return {"ok": False, "output": str(exc), "exit": False}
    for rule in wanted:
        if rule not in current:
            current.append(rule)
    return {
        "ok": True,
        "output": f"{verb}: " + (", ".join(current) or "(none)"),
        "exit": False,
    }


def _memory(state: ReplState, args: list[str]) -> str:
    if not args:
        return json.dumps(
            {**memoryfiles_mod.status(), "search": "use /memory search <term>"}, indent=2
        )
    action = args[0].lower()
    if action == "search":
        query = " ".join(args[1:]).strip()
        if not query:
            return "usage: /memory search <term>"
        try:
            store = _know(state.cfg)
            try:
                hits = store.search_documents(query, persona="nebula", limit=5)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - a missing db is a line, not a crash
            return f"knowledge.db unavailable: {type(exc).__name__}: {exc}"
        if not hits:
            return f"no documents match {query!r}"
        return "\n".join(
            f"[{hit.get('doc_id')}] {hit.get('topic')}: {str(hit.get('content') or '')[:160]}"
            for hit in hits
        )
    if action == "show" and len(args) > 1:
        return memoryfiles_mod.read(args[1]) or "(empty)"
    if action in ("set", "append") and len(args) > 2:
        text = " ".join(args[2:])
        result = (
            memoryfiles_mod.write(args[1], text)
            if action == "set"
            else memoryfiles_mod.append(args[1], text)
        )
        return json.dumps(result, indent=2)
    return "usage: /memory [search Q | show NAME | set NAME TEXT | append NAME TEXT]"


def _skills(repo: Path) -> str:
    root = repo / "skills"
    if not root.is_dir():
        return "no skills/ directory in this checkout"
    rows = []
    for directory in sorted(root.iterdir()):
        if not directory.is_dir():
            continue
        files = sorted(path.name for path in directory.glob("*.md"))
        rows.append(f"{directory.name}: {', '.join(files) if files else '(none)'}")
    return "\n".join(rows)


def _journey(state: ReplState, limit: int = 10) -> str:
    snap = state.snapshot()
    if not snap.journal:
        return "the journal is empty"
    rows = []
    for entry in snap.journal[-limit:]:
        when = str(entry.get("at") or entry.get("ts") or "")[:19]
        kind = str(entry.get("kind") or entry.get("job") or "?")
        outcome = str(entry.get("outcome") or entry.get("ok") or entry.get("provider") or "")
        rows.append(f"{when} {kind} {outcome}".strip())
    return "\n".join(rows)


def _rewind_listing(checkpoints: list[dict[str, Any]]) -> str:
    """Bare `/rewind`: what can be chosen, newest first, with the id as well."""
    if not checkpoints:
        return "no checkpoints for this session yet; one is taken before every turn"
    lines = [
        (
            "checkpoints, newest first: `/rewind <n>` restores the files and drops "
            "the turns after it"
        )
    ]
    for number, manifest in enumerate(checkpoints, 1):
        position = manifest.get("messages")
        if isinstance(position, int):
            boundary = f"keeps {position} message" + ("" if position == 1 else "s")
        else:
            boundary = "no turn boundary"
        label = str(manifest.get("label") or "turn")
        lines.append(
            f"  {number}  {str(manifest.get('created_at') or '')[:19]}  {label}  "
            f"{len(manifest.get('files') or {})} files  {boundary}  "
            f"{manifest.get('id')}"
        )
    return "\n".join(lines)


def _pick_checkpoint(
    checkpoints: list[dict[str, Any]], token: str
) -> dict[str, Any] | str:
    """The checkpoint a token names, or one sentence saying why it does not."""
    if not checkpoints:
        return "no checkpoints for this session yet; one is taken before every turn"
    if token.isdigit():
        number = int(token)
        if not 1 <= number <= len(checkpoints):
            return (
                f"no checkpoint {token}: this session has {len(checkpoints)}, "
                "1 is the newest, and bare /rewind lists them"
            )
        return checkpoints[number - 1]
    for manifest in checkpoints:
        if manifest.get("id") == token:
            return manifest
    return f"no checkpoint {token!r} in this session; bare /rewind lists them"


def _rewind(state: ReplState, args: list[str]) -> dict[str, Any]:
    """`/rewind`: the worktree and the conversation back to one checkpoint.

    Every refusal is decided before a byte moves: an unknown target, a
    checkpoint without a turn boundary, one that predates a compaction, or one
    that could not copy a path that is still dirty. Files and turns then move
    together, which is the point of the command.
    """
    checkpoints = session_mod.session_checkpoints(state.session_id)
    if not args:
        return {"ok": True, "output": _rewind_listing(checkpoints), "exit": False}
    if len(args) > 1:
        return {"ok": False, "output": "usage: /rewind [n|checkpoint-id]", "exit": False}
    picked = _pick_checkpoint(checkpoints, args[0])
    if isinstance(picked, str):
        return {"ok": False, "output": picked, "exit": False}
    manifest = picked
    position = manifest.get("messages")
    if not isinstance(position, int):
        return {
            "ok": False,
            "output": (
                f"checkpoint {manifest.get('id')} has no turn boundary, so its turns "
                "cannot be dropped; /undo restores only its files"
            ),
            "exit": False,
        }
    if position > len(state.transcript):
        return {
            "ok": False,
            "output": (
                f"checkpoint {manifest.get('id')} keeps {position} messages but this "
                f"session has {len(state.transcript)}; the context was compacted after "
                "it, so its turn boundary no longer exists"
            ),
            "exit": False,
        }
    # A skipped path is never restored; refuse only when it changed since the
    # checkpoint, so a large pre-existing untracked file the turn never touched
    # does not block every rewind.
    blocked = session_mod.skipped_changed(state.cwd, manifest)
    if blocked:
        listing = ", ".join(
            f"{row.get('path')} ({row.get('reason')})" for row in blocked[:5]
        )
        return {
            "ok": False,
            "output": (
                "cannot rewind: the checkpoint could not copy "
                + listing
                + "; commit or remove those paths first, or /undo the files only"
            ),
            "exit": False,
        }
    outcome = session_mod.restore_checkpoint(state.cwd, manifest)
    if not outcome.get("ok"):
        return {
            "ok": False,
            "output": str(outcome.get("reason") or "restore failed"),
            "exit": False,
        }
    dropped = len(state.transcript) - position
    del state.transcript[position:]
    return {
        "ok": True,
        "output": (
            f"rewound to {manifest.get('id')} ({manifest.get('label') or 'turn'})\n"
            f"files: {len(outcome.get('restored') or [])} restored, "
            f"{len(outcome.get('removed') or [])} removed\n"
            f"conversation: {dropped} message" + ("" if dropped == 1 else "s")
            + f" dropped, {len(state.transcript)} kept"
        ),
        "exit": False,
    }


def _shadow(state: ReplState, args: list[str]) -> str:
    need = set(args)
    try:
        plan = router_mod.plan(state.cfg, need=need)
    except (router_mod.RoutingError, offload_mod.OffloadError) as exc:
        return f"routing unavailable: {exc}"
    return json.dumps(
        {
            "order": plan["order"],
            "skipped": plan["skipped"],
            "need": plan["need"],
            "note": "dry run: no provider was called and no quota was spent",
        },
        indent=2,
    )


def _diff(state: ReplState, args: list[str]) -> dict[str, Any]:
    """`/diff`: the worktree review. It reads git, so there is nothing to ask."""
    from . import diffview as diffview_mod

    staged = stat = False
    path = ""
    for arg in args:
        if arg in ("--staged", "--cached", "-s"):
            staged = True
        elif arg == "--stat":
            stat = True
        elif arg.startswith("-") or path:
            return {"ok": False, "output": diffview_mod.USAGE, "exit": False}
        else:
            path = arg
    result = diffview_mod.review(state.cwd, staged=staged, stat=stat, path=path)
    return {
        "ok": bool(result.get("ok")),
        "output": str(result.get("output") or ""),
        "exit": False,
    }


MISSION_USAGE = (
    "usage: /mission [status|plan|run] "
    "[--turns N] [--hours H] [--provider NAME] [--brief FILE]"
)


def _mission(state: ReplState, args: list[str]) -> dict[str, Any]:
    """Mission status, candidates, or one bounded conductor run.

    The conductor already refuses to commit, merge or touch `main`; this is the
    same entrypoint as `faraday mission`, exposed where the owner is already
    typing. A bare `/mission` only reads settings, so it cannot spend a run.
    """
    try:
        from . import conductor as conductor_mod
    except ImportError:
        return {"ok": False, "output": "/mission is not part of this build.", "exit": False}

    settings = conductor_mod.settings(state.cfg)
    if not args or args[0].lower() in ("status", "show"):
        return {
            "ok": True,
            "output": json.dumps(
                {
                    "provider": settings["provider"],
                    "max_turns": settings["max_turns"],
                    "max_minutes": settings["max_minutes"],
                    "branch_prefix": settings["branch_prefix"],
                    "worktrees": settings["worktrees"],
                    "note": "never commits, merges, pushes or touches main",
                    "usage": MISSION_USAGE,
                },
                indent=2,
            ),
        }
    action = args[0].lower()
    if action in ("plan", "dry", "dry-run", "--dry-run"):
        dry_run, rest = True, args[1:]
    elif action in ("run", "start"):
        dry_run, rest = False, args[1:]
    else:
        return {"ok": False, "output": MISSION_USAGE}
    options: dict[str, Any] = {
        "hours": None,
        "max_turns": None,
        "provider": None,
        "brief": None,
    }
    flags = {
        "--hours": "hours",
        "--turns": "max_turns",
        "--provider": "provider",
        "--brief": "brief",
    }
    index = 0
    while index < len(rest):
        flag = rest[index]
        if flag == "--dry-run":
            dry_run = True
            index += 1
            continue
        key = flags.get(flag)
        if key is None or index + 1 >= len(rest):
            return {"ok": False, "output": MISSION_USAGE}
        value = rest[index + 1]
        if key == "hours":
            try:
                options[key] = float(value)
            except ValueError:
                return {"ok": False, "output": f"hours must be a number: {value!r}"}
        elif key == "max_turns":
            try:
                options[key] = int(value)
            except ValueError:
                return {"ok": False, "output": f"turns must be an integer: {value!r}"}
        else:
            options[key] = value
        index += 2
    result = conductor_mod.run_mission(
        state.cfg,
        hours=options["hours"],
        max_turns=options["max_turns"],
        provider=options["provider"],
        dry_run=dry_run,
        brief=options["brief"],
    )
    return {
        "ok": bool(result.get("ok")),
        "output": json.dumps(result, indent=2, default=str)[:8000],
    }


def compact_session(
    state: ReplState,
    *,
    summarise: Any = None,
    force: bool = False,
) -> dict[str, Any]:
    """Compaction over the live transcript, with the 16k/64k roster budget.

    The head is protected, bulky tool output is pruned first, and when a
    summariser is available the middle becomes one message whose text is also
    written to `knowledge.db` as a compaction lineage row. A no-op is reported
    as a no-op: forcing it under budget does not invent work.
    """
    budget = compact_mod.budget_for(state.cfg, state.agent)
    over = compact_mod.total_tokens(state.transcript) > budget
    if not over and not force:
        return {"ok": True, "compacted": False, "budget": budget, "reason": "under budget"}
    if not state.transcript:
        return {"ok": True, "compacted": False, "budget": budget, "reason": "empty transcript"}
    caller = summarise
    if caller is None:
        try:
            caller = compact_mod.summarise_with(state.cfg)
        except Exception:  # noqa: BLE001 - no summariser is a drop, not a crash
            caller = None
    record = compact_mod.compact(
        state.transcript, budget, summarise=caller, keep_head=1, keep_tail=4
    )
    if record.get("compacted"):
        state.transcript = list(record["messages"])
        lineage = compact_mod.lineage(state.cfg, record, persona=state.session.persona)
        record["lineage"] = lineage
        state.last_compaction = {
            "tokens_before": record["tokens_before"],
            "tokens_after": record["tokens_after"],
            "summary": bool(record["summary"]),
            "doc_id": lineage.get("doc_id"),
            "at": datetime.now(UTC).isoformat(),
        }
    return record


def _delegated_prompt(state: ReplState, prompt: str) -> str:
    """The compacted transcript plus this turn, in the order a reader needs it."""
    if len(state.transcript) <= 1:
        return prompt
    earlier = "\n\n".join(
        f"[{message.get('role')}] {message.get('content')}"
        for message in state.transcript[:-1]
        if message.get("content")
    )
    return f"Session context (compacted if long):\n{earlier}\n\nOwner: {prompt}"


def _local_report(state: ReplState, prompt: str) -> dict[str, Any]:
    """One local-roster answer, with the token counts Ollama actually reported.

    `runner` is the one shipped adapter that receives a count from upstream
    (`prompt_eval_count`/`eval_count` on `/api/chat`), so a turn routed through
    it is the only one that can record `reported` tokens. The report is returned
    in the same shape `offload.run` uses, with a `usage` object only when the
    model really reported one — an absent count stays absent so `costing`
    labels the turn `estimated` instead of trusting a zero.
    """
    from . import runner as runner_mod

    agent = str(config_mod.get(state.cfg, "harness", "local_agent", default="dispatcher"))
    task = str(config_mod.get(state.cfg, "harness", "local_task", default="route_request"))
    report = runner_mod.run_agent(state.cfg, agent, task, prompt)
    result: dict[str, Any] = {
        "ok": bool(report.get("ok")),
        "stdout": str(report.get("text") or ""),
        "reason": str(report.get("reason") or ""),
        "streamed": False,
        "tokens_total": int(report.get("tokens_total") or 0),
    }
    tokens = report.get("tokens") if isinstance(report.get("tokens"), dict) else {}
    if int(report.get("tokens_total") or 0) > 0:
        result["usage"] = {
            "prompt_tokens": int(tokens.get("prompt") or 0),
            "completion_tokens": int(tokens.get("completion") or 0),
        }
    return result


def turn(
    state: ReplState,
    prompt: str,
    *,
    summarise: Any = None,
    on_delta: Any = None,
) -> dict[str, Any]:
    """One delegated answer. Unverified text, and it says so."""
    pre = hooks_mod.run(
        state.cfg,
        "pre_turn",
        {
            "session_id": state.session_id,
            "prompt": prompt,
            "cwd": state.cwd,
        },
        cwd=state.cwd,
    )
    notices = list(pre["notices"])
    if pre["blocked"]:
        return {"ok": False, "reason": pre["message"], "hooks": notices}
    decision = state.session.spend()
    if not decision.allowed:
        return {"ok": False, "reason": decision.reason, "rule": decision.rule, "hooks": notices}
    need: set[str] = set()
    lowered = prompt.lower()
    if any(word in lowered for word in ("image", "photo", "picture", "screenshot")):
        need.add("vision")
    # offload.console_default decides how an ordinary turn picks its provider:
    # "auto" walks the offload chain of hosted CLIs; anything else, including the
    # key being absent, answers with the local model. A session-level `/provider`
    # choice wins over both.
    _cd = config_mod.get(state.cfg, "offload", "console_default", default=None)
    if state.session.provider:
        name = state.session.provider
    elif _cd == "auto":
        name = router_mod.route(state.cfg, need=need)
    else:
        # absent or any non-"auto" value → local path
        name = LOCAL_ROUTE
    if not name:
        return         {
            "ok": False,
            "reason": "no eligible provider; run /status or `python -m faraday_ops offload --doctor`",
            "hooks": notices,
        }
    # Before the turn's first message, so `/rewind` drops the whole turn rather
    # than half of it, and records which conversation this checkpoint belongs to.
    session_mod.checkpoint(
        state.cwd,
        label=f"before turn: {prompt[:40]}",
        messages=len(state.transcript),
        session_id=state.session_id,
    )
    state.transcript.append({"role": "user", "content": prompt})
    compacted = compact_session(state, summarise=summarise)
    delegated = _delegated_prompt(state, prompt)
    if name.strip().lower() == LOCAL_ROUTE:
        result = _local_report(state, delegated)
    else:
        kwargs: dict[str, Any] = {"cwd": state.cwd, "cancel": state.cancel}
        if on_delta is not None:
            # A provider that cannot stream simply never calls this; the final
            # report is still the same report the buffered path returns.
            kwargs["on_delta"] = on_delta
        result = offload_mod.run(state.cfg, name, delegated, **kwargs)
        if result.get("cancelled") and state.cancel.is_set():
            # offload's own wording is for a fan-out loser; this was the owner.
            result = {
                **result,
                "ok": False,
                "reason": "cancelled by the owner; the provider was stopped. "
                "/undo reverts any edits it made",
            }
    state.transcript.append(
        {
            "role": "assistant",
            "content": str(result.get("stdout") or result.get("text") or "")[:4000],
        }
    )
    state.usage = costing_mod.record(
        state.usage,
        provider=name,
        prompt=delegated,
        answer=str(result.get("stdout") or result.get("text") or ""),
        result=result,
    )
    session_mod.journal(
        state.cfg,
        {
            "at": datetime.now(UTC).isoformat(),
            "kind": "repl-turn",
            "provider": name,
            "ok": bool(result.get("ok")),
            "mode": state.session.mode,
            "perms": state.session.perms,
            "prompt_chars": len(prompt),
        },
    )
    post = hooks_mod.run(
        state.cfg,
        "post_turn",
        {
            "session_id": state.session_id,
            "prompt": prompt,
            "provider": name,
            "ok": bool(result.get("ok")),
            "cwd": state.cwd,
        },
        cwd=state.cwd,
    )
    notices.extend(post["notices"])
    return {
        "ok": bool(result.get("ok")),
        "provider": name,
        "reason": str(result.get("reason") or ""),
        "result": result,
        "compacted": bool(compacted.get("compacted")),
        "compaction": compacted,
        "streamed": bool(result.get("streamed")),
        "streaming": bool(result.get("streaming")),
        "hooks": notices,
    }


def _handle(
    state: ReplState,
    line: str,
    *,
    on_delta: Any = None,
    approve: Approver | None = None,
) -> dict[str, Any]:
    """One input line. Returns `{ok, output, exit}`; never raises for user input."""
    text = (line or "").strip()
    if not text:
        return {"ok": True, "output": status_text(state), "exit": False}
    state.history.append(text)
    if state.history_file is not None:
        history_mod.record(text, path=state.history_file)
    state.last_hooks = []
    try:
        if not text.startswith("/"):
            return _plain_text_turn(state, text, on_delta=on_delta)
        parts = split_line(text)
        command, args = parts[0].lower(), parts[1:]
        policy = command_policy(state, command, args)
        if policy is not None:
            kind, target = policy
            refusal, record = _policy_gate(
                state, kind, target, action=command, approve=approve
            )
            state.last_policy = record
            if refusal is not None:
                return refusal
            # The tool-use decision point: a hook runs after consent and before
            # the handler, so a veto leaves the workspace exactly as it was.
            pre = hooks_mod.run(
                state.cfg,
                "pre_command",
                {
                    "session_id": state.session_id,
                    "command": command,
                    "kind": kind,
                    "target": target,
                    "cwd": state.cwd,
                },
                cwd=state.cwd,
            )
            state.last_hooks = list(pre["notices"])
            if pre["blocked"]:
                return {
                    "ok": False,
                    "output": pre["message"],
                    "exit": False,
                    "hook_blocked": True,
                }
        if command in ("/quit", "/exit", "/q"):
            return {"ok": True, "output": "", "exit": True}
        if command in ("/clear", "/cls"):
            return {"ok": True, "output": "", "clear": True, "exit": False}
        if command == "/help":
            commands = custom_commands_mod.load()
            help_text = HELP
            if commands:
                entries = "\n".join(
                    f"  /{item.name}  {item.description or '(no description)'}"
                    for item in commands.values()
                )
                help_text = f"{HELP}\n\nyour commands\n{entries}"
            return {"ok": True, "output": help_text, "exit": False}
        if command == "/status":
            return {"ok": True, "output": status_text(state), "exit": False}
        if command == "/cost":
            return {
                "ok": True,
                "output": costing_mod.text(state.usage, state.cfg),
                "exit": False,
            }
        if command == "/mode":
            target = args[0] if args else ("build" if state.session.mode == "plan" else "plan")
            state.session.mode = session_mod.normalize_mode(target)
            return {"ok": True, "output": f"mode: {state.session.mode}", "exit": False}
        if command == "/perms":
            target = args[0] if args else "smart"
            state.session.perms = session_mod.normalize_perms(target)
            return {"ok": True, "output": f"permissions: {state.session.perms}", "exit": False}
        if command in ("/allow", "/deny"):
            return _rules(state, command[1:], args)
        if command == "/model":
            if not args:
                plan = router_mod.plan(state.cfg)
                return {
                    "ok": True,
                    "output": "pinned: "
                    + (state.session.provider or "(auto)")
                    + "\norder: "
                    + ", ".join(plan["order"]),
                    "exit": False,
                }
            configured = offload_mod.providers(state.cfg)
            if args[0] != LOCAL_ROUTE and args[0] not in configured:
                return {
                    "ok": False,
                    "output": f"no provider {args[0]!r}; one of: local, "
                    + ", ".join(sorted(configured)),
                    "exit": False,
                }
            state.session.provider = args[0]
            return {"ok": True, "output": f"route pinned to {args[0]}", "exit": False}
        if command == "/skills":
            return {"ok": True, "output": _skills(config_mod.REPO_ROOT), "exit": False}
        if command == "/journey":
            return {"ok": True, "output": _journey(state), "exit": False}
        if command == "/memory":
            return {"ok": True, "output": _memory(state, args), "exit": False}
        if command == "/undo":
            result = session_mod.undo(state.cwd)
            return {
                "ok": bool(result.get("ok")),
                "output": json.dumps(result, indent=2),
                "exit": False,
            }
        if command == "/rewind":
            return _rewind(state, args)
        if command == "/agent":
            roster = config_mod.get(state.cfg, "models", "roster", default={}) or {}
            if not args:
                return {
                    "ok": True,
                    "output": json.dumps(
                        {
                            "agent": state.agent,
                            "budget": compact_mod.budget_for(state.cfg, state.agent),
                            "agents": {
                                name: compact_mod.budget_for(state.cfg, name)
                                for name in sorted(roster)
                            },
                        },
                        indent=2,
                    ),
                    "exit": False,
                }
            if args[0] not in roster:
                return {
                    "ok": False,
                    "output": f"no roster agent {args[0]!r}; one of: {', '.join(sorted(roster))}",
                    "exit": False,
                }
            state.agent = args[0]
            return {
                "ok": True,
                "output": f"compaction agent: {state.agent} ({compact_mod.budget_for(state.cfg, state.agent)} tokens)",
                "exit": False,
            }
        if command == "/compact":
            result = compact_session(state, force=True)
            return {
                "ok": bool(result.get("ok")),
                "output": json.dumps(result, indent=2, default=str)[:4000],
                "exit": False,
            }
        if command == "/retry":
            prompt = " ".join(args).strip()
            if not prompt:
                return {"ok": False, "output": "usage: /retry <prompt>", "exit": False}
            result = session_mod.retry(state.cfg, prompt, root=state.cwd)
            inner = result.get("result") if isinstance(result.get("result"), dict) else {}
            if result.get("ok") and inner.get("ok"):
                # A retry is a delegated turn: it spends tokens, so it counts.
                state.usage = costing_mod.record(
                    state.usage,
                    provider=str(result.get("provider") or "retry"),
                    prompt=prompt,
                    answer=str(inner.get("stdout") or ""),
                    result=inner,
                )
            return {
                "ok": bool(result.get("ok")),
                "output": json.dumps(result, indent=2)[:4000],
                "exit": False,
            }
        if command == "/diff":
            return _diff(state, args)
        if command == "/shadow":
            return {"ok": True, "output": _shadow(state, args), "exit": False}
        if command == "/delegate":
            if len(args) < 2:
                return {"ok": False, "output": "usage: /delegate <provider> <task>", "exit": False}
            result = session_mod.delegate(
                state.cfg,
                args[0],
                " ".join(args[1:]),
                mode=state.session.mode,
                perms=state.session.perms,
                allow=state.session.allow,
                deny=state.session.deny,
                cwd=state.cwd,
            )
            child = result.get("usage") if isinstance(result.get("usage"), dict) else None
            total = child.get("total") if isinstance(child, dict) else None
            if result.get("ok") and isinstance(total, dict):
                # The unit's tokens were spent for this session; fold them in
                # with the child's own numbers rather than estimating again.
                sources = child.get("sources") if isinstance(child.get("sources"), dict) else {}
                reported_only = bool(sources.get("reported")) and not sources.get("estimated")
                state.usage = costing_mod.absorb(
                    state.usage,
                    provider=args[0],
                    prompt_tokens=int(total.get("prompt_tokens") or 0),
                    completion_tokens=int(total.get("completion_tokens") or 0),
                    source="reported" if reported_only else "estimated",
                )
            return {
                "ok": bool(result.get("ok")),
                "output": json.dumps(result, indent=2),
                "exit": False,
            }
        if command == "/desktop":
            from . import desktop as desktop_mod

            verb = args[0].lower() if args else "status"
            rest = args[1:]
            if verb == "status":
                return {
                    "ok": True,
                    "output": json.dumps(desktop_mod.status(state.cfg), indent=2, default=str),
                    "exit": False,
                }
            if verb == "revoke":
                outcome = desktop_mod.revoke(state.cfg, actor="repl")
                return {
                    "ok": bool(outcome.get("ok")),
                    "output": json.dumps(outcome, indent=2, default=str),
                    "exit": False,
                }
            if verb == "grant":
                minutes = 10.0
                reason_parts = list(rest)
                if reason_parts:
                    try:
                        parsed_min = float(reason_parts[0])
                    except ValueError:
                        parsed_min = None
                    if parsed_min is not None and parsed_min > 0:
                        minutes = parsed_min
                        reason_parts = reason_parts[1:]
                reason_text = " ".join(reason_parts).strip() or "owner repl desktop grant"
                # Never create a desktop grant without an explicit interactive approval callback.
                if approve is None or not callable(approve):
                    return {
                        "ok": False,
                        "output": json.dumps(
                            {
                                "ok": False,
                                "reason": "desktop grant needs interactive owner approval; run `faraday desktop grant` in a terminal",
                            },
                            indent=2,
                        ),
                        "exit": False,
                    }
                if state.session.perms == "auto":
                    grant_decision = session_mod.Decision(
                        True,
                        ask=True,
                        reason=f"grant {minutes:g}m owner desktop access: {reason_text[:80]}",
                        rule="desktop.grant",
                    )
                    if not approve(grant_decision, "/desktop grant"):
                        return {"ok": False, "output": "declined desktop grant", "exit": False}
                outcome = desktop_mod.grant(
                    state.cfg, minutes, reason_text, actor="repl"
                )
                return {
                    "ok": bool(outcome.get("ok")),
                    "output": json.dumps(outcome, indent=2, default=str),
                    "exit": False,
                }
            return {
                "ok": False,
                "output": "usage: /desktop [status | grant [minutes] <reason> | revoke]",
                "exit": False,
            }
        if command == "/drive":
            try:
                from . import drive as drive_mod
            except ImportError:
                return {"ok": False, "output": "/drive is not part of this build.", "exit": False}

            goal = " ".join(args).strip()
            if not goal:
                return {"ok": False, "output": "usage: /drive <goal>", "exit": False}
            result = drive_mod.begin(state.cfg, goal=goal, actor="repl")
            return {
                "ok": bool(result.get("ok")),
                "output": json.dumps(result, indent=2),
                "exit": False,
            }
        if command == "/action":
            from . import playbooks as playbooks_mod

            if not args:
                found = playbooks_mod.discover(state.cwd)
                return {
                    "ok": True,
                    "output": json.dumps(
                        [{"name": book.name, "steps": len(book.steps)} for book in found["books"]],
                        indent=2,
                    ),
                    "exit": False,
                }
            book = playbooks_mod.find(state.cwd, args[0])
            if book is None:
                return {"ok": False, "output": f"no playbook {args[0]!r}", "exit": False}
            return {
                "ok": True,
                "output": json.dumps(book.as_dict(), indent=2),
                "exit": False,
            }
        if command == "/cad":
            cad_mod = plugin_api.provided("cad")
            if cad_mod is None:
                return {
                    "ok": True,
                    "output": "CAD is not available in this build.",
                    "exit": False,
                }
            if not args:
                return {
                    "ok": True,
                    "output": json.dumps(
                        {
                            "usage": "/cad <reference> [cutter|bobblehead]",
                            "path": "OpenSCAD+BOSL2 authority; build123d exports STEP",
                            "tracks": {
                                "A": "trace + scadgen (2D art to 2.5D)",
                                "B": "build123d/OpenSCAD parametric parts",
                                "C": "blender_harness organic renders",
                                "D": "photo to base mesh (own command: photogen)",
                            },
                        },
                        indent=2,
                    ),
                    "exit": False,
                }
            kind = args[1] if len(args) > 1 else "cutter"
            result = cad_mod.build_image(state.cfg, args[0], kind=kind)
            return {
                "ok": bool(result.get("ok")),
                "output": json.dumps(result, indent=2, default=str)[:6000],
                "exit": False,
            }
        if command == "/mission":
            return {**_mission(state, args), "exit": False}
        if command == "/session":
            return {
                "ok": True,
                "output": json.dumps(
                    {
                        "id": state.session_id,
                        "resumed": state.resumed,
                        "turns": sum(
                            1 for message in state.transcript if message.get("role") == "user"
                        ),
                        "steps_this_process": state.session.steps,
                        "prior_steps": state.prior_steps,
                        "agent": state.agent,
                        "forked_from": state.forked_from or None,
                        "usage": costing_mod.summary(state.usage, state.cfg),
                        "rules": {
                            "allow": state.session.allow,
                            "deny": state.session.deny,
                        },
                        "cwd": state.cwd,
                        "last_compaction": state.last_compaction,
                        "saved": state.last_save,
                        "resume_with": f"faraday repl --resume {state.session_id}",
                    },
                    indent=2,
                ),
                "exit": False,
            }
        if command == "/sessions":
            limit = int(args[0]) if args and args[0].isdigit() else 10
            return {
                "ok": True,
                "output": json.dumps(session_mod.list_sessions(limit), indent=2),
                "exit": False,
            }
        if command == "/nebula":
            return {
                "ok": True,
                "output": (
                    "the Nebula lives in `faraday repl`; Ctrl+N toggles it there "
                    "(and `/nebula on|off` does the same from the prompt)"
                ),
                "exit": False,
            }
        if command == "/dash":
            return {
                "ok": True,
                "output": "run `faraday dashboard` in another terminal, or `python -m faraday_ops dashboard`",
                "exit": False,
            }
        if command == "/auth":
            result = authwatch_mod.status(state.cfg)
            return {"ok": True, "output": json.dumps(result, indent=2)[:4000], "exit": False}
        if command == "/daemons":
            specs = units_mod.load()
            return {
                "ok": True,
                "output": json.dumps([spec.as_dict() for spec in specs], indent=2),
                "exit": False,
            }
        custom = custom_commands_mod.load().get(command[1:])
        if custom is not None:
            raw_line = (line or "").lstrip()
            token = raw_line.split(None, 1)[0] if raw_line else ""
            arguments = raw_line[len(token) :].lstrip()
            return _plain_text_turn(
                state,
                custom_commands_mod.expand(custom, arguments),
                on_delta=on_delta,
            )
        return {"ok": False, "output": f"unknown command {command}; /help", "exit": False}
    except (session_mod.SessionError, router_mod.RoutingError, offload_mod.OffloadError) as exc:
        return {"ok": False, "output": str(exc), "exit": False}
    except Exception as exc:  # noqa: BLE001 - one bad command must not end the session
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}", "exit": False}


def _plain_text_turn(
    state: ReplState, prompt: str, *, on_delta: Any = None
) -> dict[str, Any]:
    """Use the ordinary delegated-turn path for plain text and custom prompts."""
    state.session.last_prompt = prompt
    outcome = turn(state, prompt, on_delta=on_delta)
    state.last_hooks = list(outcome.get("hooks") or [])
    if not outcome.get("ok"):
        failed = {
            "ok": False,
            "output": str(outcome.get("reason") or "turn failed"),
            "exit": False,
        }
        if outcome.get("rule"):
            failed["rule"] = outcome["rule"]
        return failed
    inner = outcome.get("result") or {}
    body = str(inner.get("stdout") or inner.get("text") or "").strip()
    suffix = (
        ""
        if inner.get("ok")
        else f"\n[provider failed: {inner.get('reason') or inner.get('blocker') or ''}]"
    )
    note = ""
    if outcome.get("compacted"):
        record = outcome.get("compaction") or {}
        note = (
            f"\n[context compacted {record.get('tokens_before')} -> "
            f"{record.get('tokens_after')} tokens]"
        )
    return {
        "ok": True,
        "output": f"({outcome['provider']}) unverified\n{body or '(no output)'}{suffix}{note}",
        "exit": False,
    }


def handle(
    state: ReplState,
    line: str,
    *,
    on_delta: Any = None,
    approve: Approver | None = None,
) -> dict[str, Any]:
    """The one conversation entry point, with persistence around every line.

    Slash commands and delegated turns return the same shape. `on_delta` is
    only used by the delegated path; a command never emits streamed text, so
    deterministic output remains exactly what it was. `approve` is the UI's
    consent callback: without one, an `ask` decision is a refusal.
    """
    state.last_policy = None
    state.last_hooks = []
    result: dict[str, Any] = {"ok": False, "output": "", "exit": False}
    try:
        result = _handle(state, line, on_delta=on_delta, approve=approve)
    finally:
        save_session(state)
        result.setdefault("session_id", state.session_id)
        result.setdefault("streamed", False)
        result.setdefault("resumed", state.resumed)
        if state.last_policy is not None:
            result.setdefault("policy", state.last_policy)
    if state.last_hooks:
        result.setdefault("hooks", [])
        result["hooks"] = [*(result.get("hooks") or []), *state.last_hooks]
    command = _policy_line(state, line)
    if command is not None and not result.get("hook_blocked"):
        kind, target = command
        post = hooks_mod.run(
            state.cfg,
            "post_command",
            {
                "session_id": state.session_id,
                "command": line.strip().split()[0].lower(),
                "kind": kind,
                "target": target,
                "ok": bool(result.get("ok")),
                "cwd": state.cwd,
            },
            cwd=state.cwd,
        )
        if post["notices"]:
            result.setdefault("hooks", [])
            result["hooks"] = [*(result.get("hooks") or []), *post["notices"]]
    result.pop("hook_blocked", None)
    return result


def _policy_line(state: ReplState, line: str) -> tuple[str, str] | None:
    """The `(kind, target)` this input already had to clear, or None.

    `handle` re-derives it so `post_command` fires for exactly the commands
    `pre_command` guarded, without threading the decision through every return.
    """
    text = (line or "").strip()
    if not text.startswith("/"):
        return None
    parts = split_line(text)
    if not parts:
        return None
    return command_policy(state, parts[0].lower(), parts[1:])


def split_line(text: str) -> list[str]:
    """A slash line's words: shell quoting when it parses, plain words when not.

    `/memory set MEMORY.md don't ...` and `/delegate alpha it's broken` are
    prose; an apostrophe there is not an unclosed quote. `_handle` and
    `_policy_line` share this, so the hooks see the same words the handler does.
    """
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _line_approver(decision: session_mod.Decision, action: str) -> bool:
    """Line mode's consent prompt; a pipe is not a person, so it says no."""
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(
            f"approve {action}? {decision.reason} [rule {decision.rule}] [y/N] "
        )
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in ("y", "yes")


def _run_scripted(
    state: ReplState, line: str, *, fmt: str, out: TextIO
) -> int:
    """One line, no console: the answer, one JSON object, or JSON lines.

    `stream` writes every provider chunk the moment it arrives and always ends
    with the same `final` object `json` prints, so a consumer can ignore the
    deltas and read only the last line. Diagnostics never go to stdout, so the
    output stays parseable when it is piped.
    """
    deltas = 0

    def on_delta(chunk: str) -> None:
        nonlocal deltas
        if not chunk:
            return
        deltas += 1
        out.write(json.dumps({"type": "delta", "text": chunk}, default=str) + "\n")
        out.flush()

    result = handle(state, line, on_delta=on_delta if fmt == "stream" else None)
    payload = {
        "ok": bool(result.get("ok")),
        "exit": bool(result.get("exit")),
        "session_id": str(result.get("session_id") or state.session_id),
        "output": str(result.get("output") or ""),
        "policy": result.get("policy"),
        "hooks": [str(item) for item in (result.get("hooks") or [])],
        "usage": costing_mod.summary(state.usage, state.cfg),
        "streamed": bool(deltas or result.get("streamed")),
        "resumed": bool(result.get("resumed")),
    }
    # Hook chatter is a diagnostic: it goes to stderr so stdout stays exactly the
    # answer (or exactly the one JSON object a script parses), and --quiet drops
    # it like every other informational notice.
    for notice in payload["hooks"]:
        verbosity_mod.info(notice)
    if fmt == "json":
        out.write(json.dumps(payload, indent=2, default=str) + "\n")
    elif fmt == "stream":
        out.write(json.dumps({"type": "final", **payload}, default=str) + "\n")
    else:
        out.write(payload["output"] + "\n")
    out.flush()
    return 0 if payload["ok"] else 1


def attach_history(state: ReplState) -> None:
    """Give a state the shared prompt history from the harness home.

    Both the console and line mode read the same file, so `Ctrl+O` and the arrow
    keys remember every earlier session. A scripted `--exec` run never calls
    this, so it cannot write a line nobody typed at a prompt.
    """
    state.history = history_mod.load()
    state.history_file = history_mod.file_path()
    history_mod.seed_readline(state.history)


def run(
    cfg: dict[str, Any],
    *,
    exec_line: str | None = None,
    exec_format: str = "text",
    provider: str = "",
    cwd: str | os.PathLike[str] | None = None,
    stream: TextIO | None = None,
    no_tui: bool = False,
    resume_id: str | None = None,
    fork: str | None = None,
    mode: str | None = None,
    perms: str | None = None,
    allow: list[str] | None = None,
    deny: list[str] | None = None,
    backdrop: str | None = None,
    transparent: bool = False,
) -> int:
    forked: dict[str, Any] | None = None
    if fork:
        try:
            forked = session_mod.fork_session(fork)
        except session_mod.SessionError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(
            f"[faraday] forked {forked['source']} -> {forked['id']}", file=sys.stderr
        )
        resume_id = str(forked["id"])
    if resume_id:
        try:
            state = load_state(cfg, resume_id, cwd=cwd, out=stream or sys.stdout, provider=provider)
        except session_mod.SessionError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        if mode:
            state.session.mode = session_mod.normalize_mode(mode)
        if perms:
            state.session.perms = session_mod.normalize_perms(perms)
    else:
        state = ReplState(
            cfg=cfg,
            session=session_mod.Session(
                provider=provider, mode=mode or "build", perms=perms or "smart"
            ),
            cwd=str(Path(cwd).resolve()) if cwd else os.getcwd(),
            out=stream or sys.stdout,
        )
    try:
        state.session.allow = session_mod.normalize_rules(
            [*state.session.allow, *(allow or [])]
        )
        state.session.deny = session_mod.normalize_rules(
            [*state.session.deny, *(deny or [])]
        )
    except session_mod.SessionError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 2
    # Persist the new id before the first turn. A crash after this point leaves a
    # discoverable session rather than an id that only existed on screen.
    save_session(state)
    if forked is not None and exec_line is None:
        state.say(f"forked {forked['source']} -> {forked['id']}")
    if exec_line is not None and exec_line.strip() == "-":
        exec_line = _read_stdin()
    if exec_line is not None:
        # `--exec`/`-p` is for scripts: one line in, one answer out, no banner.
        # Even an empty line is scripted: it must never fall through into a
        # full-screen console a caller cannot see or drive.
        fmt = exec_format if exec_format in EXEC_FORMATS else "text"
        return _run_scripted(state, exec_line, fmt=fmt, out=state.out)
    attach_history(state)
    if not no_tui:
        # The console is the default on a terminal. If its import fails or this
        # is not a terminal, say which and fall through to the line REPL. The
        # old silent `except ImportError: pass` is why an ordinary `faraday`
        # could drop into the line prompt and look like the old harness.
        try:
            from . import tui as tui_mod
        except ImportError as exc:
            state.say(
                f"console unavailable: {type(exc).__name__}: {exc}"
                "  ·  line mode; `faraday repl --no-tui` silences this"
            )
        else:
            if tui_mod.run_if_interactive(
                state, cwd=state.cwd, backdrop=backdrop, transparent=transparent
            ):
                return 0
            disabled = os.environ.get("FARADAY_TUI", "").strip().lower() in (
                "0",
                "false",
                "no",
                "off",
            )
            reason = (
                "FARADAY_TUI is disabled" if disabled else "stdin/stdout is not a terminal"
            )
            state.say(f"console not started: {reason}  ·  line mode")
    state.say(state_view_mod.status_line(state.snapshot()))
    state.say(f"session: {state.session_id}" + ("  (resumed)" if state.resumed else ""))
    if state.resumed:
        prior = history_text(state)
        if prior:
            state.say("\nprior turns\n" + prior)
    # Bare `faraday` is the screen the owner lands on; name the two other doors
    # so the dashboard and a fresh REPL do not have to be remembered.
    state.say(
        "next: /help for commands  ·  `faraday dashboard` for the control plane"
        "  ·  `faraday repl --no-tui` for this line mode"
    )
    while True:
        try:
            line = input(PROMPT)
        except (EOFError, KeyboardInterrupt):
            state.say()
            return 0
        result = handle(state, line, approve=_line_approver)
        if result.get("clear") and getattr(state.out, "isatty", lambda: False)():
            state.out.write("\033[2J\033[H")
            state.out.flush()
        if result["output"]:
            state.say(str(result["output"]))
        for notice in result.get("hooks") or []:
            state.say(str(notice))
        if result["exit"]:
            return 0
