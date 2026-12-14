"""Types, constants, request parsing and history bounds for the workbench runtime."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import compact as compact_mod
from .. import context_glue
from .. import seats
from .. import session as session_mod
from . import planned as planned_mod
from .errors import WorkbenchError
from .reasoning import strip_reasoning
from .runtime_tooling import _summarise_dropped
from .store import WorkbenchStore

COMPLETION_NUDGES = 3

# Measured with gemma4:12b: asked how to ssh into this computer, it searched an empty folder and
# reported itself blocked, 0 of 7 answers usable.
HOW_TO_RULE = (
    "A how-to or general question is answered from what you know, step by step with the exact "
    "commands, even when the workspace is empty or has nothing to do with it. Do not search the "
    "workspace for such an answer and never call it blocked. Write what only the person knows as a "
    "placeholder, such as ssh USER@ADDRESS, and say how to find it. Only claims about this project "
    "or this machine's current state need evidence. Write plain text, not LaTeX."
)
# Measured 2026-12-01 (on the page, run-8e1): asked to "build me my own website", the local model answered
# with seven questions about the owner's name, bio and colours and wrote nothing; the owner has to ask again.
BUILD_RULE = (
    "When asked to make something (a website, a page, an app, a script) and details are missing, "
    "build it now. Do not end your turn with a list of questions. Use clearly marked placeholders for "
    "what only the owner knows (their name, bio, links: write them as YOUR NAME, you@example.com) and "
    "never invent facts about a person. Choose the design yourself, write the files with the tools, "
    "and in the report say what you assumed and what to replace. Ask with ask_owner only for a "
    "decision that cannot be undone or cannot be made safely. To read a file or list a folder use "
    "fs_read and fs_list, not a shell command. After you write a web page (.html), call page_look on it "
    "once: it shows what a visitor sees, including text that is invisible or too faint to read and a "
    "page too wide for a phone. Fix what it reports."
)
# Measured 2026-12-01: a site the local model wrote had an invisible hero name and headline, very faint body
# text and a large empty area, because the model never looks at what it builds.
LOOK_ASK = (
    "You wrote {files} but have not looked at the page. Call page_look on it once now, read what it "
    "reports (text that is invisible or too faint, a page wider than a phone, errors, files that did not "
    "load), fix what is wrong, then finish."
)
BUILD_NUDGE = (
    "Do not ask me to go ahead: the owner already did. Write the files now with fs_write, using the "
    "marked placeholders and the design you chose, then report what you assumed."
)

# A run that only reads for this many steps in a row is told to write something
# or hand work off. Measured 2026-11-28: three runs on a 52k-token model made 34
# steps in 30 minutes, 39 file reads and no write, because every step re-read
# the same full window.
EXPLORE_LIMIT = 12
# Tools that hand work to another agent, announced while it happens.
HANDOFF_TOOLS = frozenset({"delegate", "agent_spawn"})
PROGRESS_TOOLS = frozenset({"fs_write", "fs_edit", "fs_patch", "delegate", "agent_spawn"})
REWRITE_LIMIT = 3  # writes to one path beyond this many are not progress
WRITE_TOOLS = frozenset({"fs_write", "fs_edit", "fs_patch"})

TERMINAL_EVENTS = ("run.done", "run.failed", "run.cancelled")
ALLOWED_PERMS = ("smart", "manual", "full_access")
ALLOWED_EFFORTS = ("", "low", "medium", "high")
HISTORY_MAX_MESSAGES = 20
HISTORY_MAX_CHARS = 12_000
HISTORY_MAX_MESSAGE_CHARS = 4_000
HISTORY_MAX_VERBATIM_CHARS = 80_000  # the most a big window can buy
HISTORY_SUMMARY_CHARS = 1_500

_SERVICE_RULES = frozenset({"deny:systemctl", "deny:/etc/systemd/"})
LOOP_WARN = 3  # consecutive failures of one tool before the model is told to stop
LOOP_STOP = 8  # ...and before the run is ended with a report
REPEAT_MIN_OUTCOME = 40  # a shorter result is too thin to call a repeat
MAX_QUESTIONS = 5  # questions one run may put to the owner
MAX_STEERS = 20
MAX_OWNER_TEXT = 4000
_ALERT_REASONS = ("budget", "gpu", "thermal", "policy_refused")

MAX_YIELDS = 20  # model calls one background run gives up and repeats for the owner
MAX_PAUSE_S = 3600.0  # the most one background run waits for the owner, altogether
_PENDING_LEASE = "pending"  # reserves the GPU slot between the budget check and the lease


def _runtime_mod() -> Any:
    return sys.modules.get(f"{__package__}.runtime")


def ends_by_asking(text: str) -> bool:
    """Does this answer end by asking whether to go on or for details?"""
    tail = text.strip()[-300:]
    return tail.endswith("?") or "shall i go ahead" in tail.lower()


def _user_profile_context(
    store: WorkbenchStore, cfg: dict[str, Any] | None = None, query: str = "", trust: str | None = None, hosted: bool = False
) -> str:
    if hosted and trust is None:
        trust = "none"
    return context_glue.build_owner_context(cfg or {}, store=store, query=query, hosted=hosted, trust=trust)


def _effective_model(request: RunRequest) -> str:
    """Return the model to use for a run.

    The request's own ``model`` wins; when it is empty the environment
    variable ``FARADAY_MODEL`` is consulted as a fallback.  When neither
    is set the string is empty and routing proceeds normally.
    """
    if request.model:
        return request.model
    env = os.environ.get("FARADAY_MODEL", "").strip()
    return env


def made_progress(calls: Iterable[Any], writes: dict[str, int] | None = None) -> bool:
    """Did these calls write something new or hand work to someone who will?

    `calls` are tool names or call dicts. With `writes` (path -> count, kept by the caller) a path
    written more than REWRITE_LIMIT times stops counting: a model that has run out of ideas rewrites
    its log file and looks busy (a local model did exactly that for 40 steps).
    """
    rewrite_limit = int(getattr(_runtime_mod(), "REWRITE_LIMIT", REWRITE_LIMIT))
    progressed = False
    for call in calls:
        name = call if isinstance(call, str) else str(call.get("name") or "")
        if name not in PROGRESS_TOOLS:
            continue
        if writes is not None and name in WRITE_TOOLS and not isinstance(call, str):
            path = str((call.get("arguments") or {}).get("path") or "")
            if path:
                writes[path] = writes.get(path, 0) + 1
                if writes[path] > rewrite_limit:
                    continue
        progressed = True
    return progressed


@dataclass(frozen=True)
class RunRequest:
    prompt: str
    workspace: str
    agent: str = "builder"
    mode: str = "build"
    perms: str = "smart"
    session_id: str = ""
    parent_run_id: str = ""
    route: str = "auto"
    # A new conversation's own worktree: "" asks the setting, "commit" leaves uncommitted work out, "off" refuses
    # one, and "ask" stops when there is uncommitted work so the owner can say which.
    worktree: str = ""
    # A command the owner typed: the run is done when it passes.
    until: str = ""
    # The owner allowed ordinary changes (files, commands) for this run from
    # the start, so Faraday plans once instead of asking again at every step.
    # The plan run whose approvals the owner agreed to, and the items they ticked.
    plan_run_id: str = ""
    plan_items: tuple[tuple[str, str], ...] = ()
    # One model the owner aimed this run at (a catalogue id), or "" to route.
    model: str = ""
    # Providers switched on for this project; empty means every provider may answer.
    providers: tuple[str, ...] = ()
    # Relative paths configured read-only for this run.
    readonly_paths: tuple[str, ...] = ()
    # Session effort level requested by the owner.
    effort: str = ""

    @classmethod
    def from_body(cls, body: Any) -> RunRequest:
        seats_mod = getattr(_runtime_mod(), "seats", seats)
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise WorkbenchError(400, "invalid_prompt", "prompt is required")
        if len(prompt) > 16_000:
            raise WorkbenchError(
                413,
                "prompt_too_large",
                "prompt is longer than the 16000-character limit",
            )
        workspace = str(body.get("workspace") or "").strip()
        if not workspace:
            raise WorkbenchError(400, "invalid_workspace", "workspace is required")
        perms = str(body.get("perms") or "smart").strip().lower()
        if perms in ("yolo", "yes", "danger"):
            raise WorkbenchError(
                400, "invalid_permissions", "yolo is refused; use smart, manual, or full_access"
            )
        if perms in ("full-access", "full access"):
            perms = "full_access"
        if perms not in ALLOWED_PERMS:
            raise WorkbenchError(
                400, "invalid_permissions", "permissions must be smart, manual, or full_access"
            )
        mode = str(body.get("mode") or "build").strip().lower()
        if mode not in ("plan", "build"):
            raise WorkbenchError(400, "invalid_mode", "mode must be plan or build")
        route = str(body.get("route") or "auto").strip().lower()
        if route not in seats_mod.ROUTES:
            route = "auto"
        raw_providers = body.get("providers")
        providers = ()
        if isinstance(raw_providers, list):
            providers = tuple(
                dict.fromkeys(
                    str(item).strip().lower()
                    for item in raw_providers
                    if str(item).strip()
                )
            )[:8]
        raw_ro = body.get("readonly_paths")
        readonly_paths: tuple[str, ...] = ()
        if isinstance(raw_ro, list):
            readonly_paths = tuple(
                str(item).strip() for item in raw_ro if str(item).strip()
            )
        effort = str(body.get("effort") or "").strip().lower()
        if effort not in ALLOWED_EFFORTS:
            raise WorkbenchError(400, "invalid_effort", "effort must be low, medium, or high")
        return cls(
            prompt=prompt,
            workspace=workspace,
            agent=str(body.get("agent") or "builder").strip() or "builder",
            mode=mode,
            perms=perms,
            session_id=str(body.get("session_id") or "").strip(),
            parent_run_id=str(body.get("parent_run_id") or "").strip(),
            route=route,
            until=body["until"].strip() if isinstance(body.get("until"), str) else "",
            **_approved_plan(body.get("approved_plan")),
            model=str(body.get("model") or "").strip()[:120],
            providers=providers,
            worktree=body.get("worktree") if body.get("worktree") in ("ask", "commit", "off") else "",
            readonly_paths=readonly_paths,
            effort=effort,
        )


def _approved_plan(raw: Any) -> dict[str, Any]:
    """The plan approvals a build request carries; checked against the plan at start."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise WorkbenchError(400, "invalid_plan", "approved_plan needs a run_id and items")
    items = tuple(
        (str(row.get("kind") or ""), str(row.get("target") or ""))
        for row in raw["items"][: planned_mod.MAX_ITEMS]
        if isinstance(row, dict)
    )
    return {"plan_run_id": str(raw.get("run_id") or "").strip(), "plan_items": items}


def _only_a_service(decision: Any, command: str) -> bool:
    """Refused for naming a system service, and for nothing else on the line."""
    parts = (session_mod.denied_reason(part) for part in session_mod._segments(command))
    return decision.rule in _SERVICE_RULES and all(part is None or part.rule in _SERVICE_RULES for part in parts)


def _bounded_history(
    record: dict[str, Any], current_prompt: str, *, window_tokens: int | None = None
) -> list[dict[str, str]]:
    """The recent turns of a resumed session, newest first in the budget.

    The session transcript is the canonical record, but it can also carry system
    messages and arbitrary historical shapes. Only plain user/assistant text is
    replayed, and the current prompt is removed because the worker adds it after
    the workspace line. This keeps a long session bounded instead of letting the
    model's context grow with every run.

    When *window_tokens* is provided the verbatim character budget scales from
    that window (a quarter at four characters per token, floored at 12 000).
    If the transcript would drop turns a one-line extractive summary is prepended
    so nothing vanishes silently.
    """
    max_messages = int(getattr(_runtime_mod(), "HISTORY_MAX_MESSAGES", HISTORY_MAX_MESSAGES))
    transcript = [
        message
        for message in record.get("transcript") or []
        if isinstance(message, dict)
    ]
    if transcript:
        last = transcript[-1]
        if (
            last.get("role") == "user"
            and str(last.get("content") or "") == current_prompt
        ):
            transcript = transcript[:-1]

    # The verbatim budget follows the model's window (a quarter of it), within 12 000 .. 80 000 characters.
    if window_tokens is not None:
        budget = min(HISTORY_MAX_VERBATIM_CHARS, max(HISTORY_MAX_CHARS, window_tokens * compact_mod.CHARS_PER_TOKEN // 4))
    else:
        budget = HISTORY_MAX_CHARS

    recent = transcript[-max_messages:]
    offset = len(transcript) - len(recent)
    history: list[dict[str, str]] = []
    oldest_kept: int | None = None
    for index in range(len(recent) - 1, -1, -1):
        message = recent[index]
        role = message.get("role")
        content = str(message.get("content") or "").strip()
        if role == "assistant":
            content = strip_reasoning(content)
            if message.get("thinking") or message.get("reasoning_content"):
                content = strip_reasoning(content)
        if role not in ("user", "assistant") or not content or budget <= 0:
            continue
        content = content[: min(HISTORY_MAX_MESSAGE_CHARS, budget)]
        history.append({"role": role, "content": content})
        budget -= len(content)
        oldest_kept = offset + index
    history.reverse()

    # Everything older than the oldest turn kept verbatim is summarised, not lost.
    dropped = transcript if oldest_kept is None else transcript[:oldest_kept]
    summary = _summarise_dropped(dropped)
    if summary:
        history.insert(0, {"role": "user", "content": summary})
    return history


@dataclass
class _Control:
    request: RunRequest
    run_id: str
    workspace: Path
    session_id: str
    record: dict[str, Any]
    model: Any
    lease_token: str = ""
    budget: dict[str, Any] = field(default_factory=dict)
    budget_start_minutes: float = 0.0
    budget_settled: bool = False
    budget_blocked: str = ""
    budget_wait: str = ""
    monitor: Any = None
    cancel: threading.Event = field(default_factory=threading.Event)
    cancel_reason: str = "owner cancelled the run"
    rambles: int = 0
    pace: Any = None
    approval_event: threading.Event = field(default_factory=threading.Event)
    approval_decision: bool | str | None = None
    approval_id: str = ""
    # Exact (kind, target) requests the owner approved with the plan. Only
    # file changes and commands without the network can be here.
    planned: frozenset[tuple[str, str]] = frozenset()
    # Non-network local kinds ("write", "shell") granted for the rest of this turn.
    grant_run_kinds: set[str] = field(default_factory=set)
    # The owner's reply to a pending question, and how many were asked.
    answer_text: str = ""
    questions: int = 0
    # What the owner said while the run worked; closed once the run stops listening.
    steering: list[str] = field(default_factory=list)
    steers: int = 0
    steering_closed: bool = False
    # The sandbox this run's commands get, and why it is weaker than configured.
    sandbox: str = "off"
    # The owner started it and is waiting; any other run goes after such a one on the GPU.
    front: bool = False
    paused_s: float = 0.0
    # Time spent waiting for the owner to answer; not counted as the run's own.
    waited_s: float = 0.0
    yields: int = 0
    lease_pending: bool = False  # it started behind the owner's run and has no lease yet
    # What this run was given or read, and the pages it wrote: to name details nobody gave it.
    sources: list[str] = field(default_factory=list)
    sources_chars: int = 0
    pages: list[str] = field(default_factory=list)
    # Rules for certain files, in a folder the owner trusts; each is given with the first file it is for.
    rules: Any = None
    # What decides that the run is done, when the owner asked for one.
    check: Any = None
    # Set when `workspace` is this conversation's worktree of it.
    project: Path | None = None
    sandbox_note: str = ""
    finished: bool = False
    steps: int = 0
    runtime_s: float = 0.0
    usage: dict[str, int] = field(default_factory=lambda: {"prompt": 0, "completion": 0})
    plan_refusals: int = 0
    service_refused: bool = False
    # What the run did and last said, kept so a failure can explain itself in plain words.
    activity: list[tuple[str, str, bool]] = field(default_factory=list)
    last_text: str = ""
    fail_streak: dict[str, int] = field(default_factory=dict)
    repeat_key: str = ""
    repeat_streak: int = 0
    started: float = field(default_factory=time.monotonic)
    thread: threading.Thread | None = None
    resolution: Any = None
    hosted_only: bool = False
    # Models this run was meant to use but skipped before its first call, each with the reason.
    passed_over: list[str] = field(default_factory=list)
    # The model the run started with, to name it when it fails.
    model_name: str = ""
    screen_state: Any = None
    screen_approval_paths: dict[str, str] = field(default_factory=dict)
    screen_disabled_reason: str = ""
    sessions_dir: Path | None = None  # resolved once at start, so a late save lands where the run began


def _passed_over_local(
    specs: list[dict[str, Any]],
    hosted: Callable[[dict[str, Any]], bool],
    why: str,
    budget: dict[str, Any],
) -> list[str]:
    """One line per local model the GPU gate refused, in the owner's words."""
    spent = float(budget.get("minutes") or 0.0)
    cap = float(budget.get("cap") or 0.0)
    if why and cap and spent >= cap:
        reason = (
            f"GPU minutes for today are used up ({spent:.0f} of {cap:.0f}; "
            "`faraday gpu extend` adds more)"
        )
    else:
        reason = why or "another run holds the local GPU lease"
    names = [
        str(spec.get("model") or "?") for spec in specs if isinstance(spec, dict) and not hosted(spec)
    ]
    return [f"local {name}: {reason}" for name in dict.fromkeys(names)]


def _tried(control: _Control, exc: BaseException, text: str) -> str:
    """`text`, or every model the run tried or skipped with its reason when there was more than one."""
    attempts = getattr(exc, "attempts", None) or getattr(exc.__cause__, "attempts", None)
    if not control.passed_over and not attempts:
        return text
    if not attempts:
        name = str(getattr(control.model, "model", "") or control.model_name or "the model")
        attempts = [f"{name}: {text}"]
    return "; ".join([*control.passed_over, *attempts])
