"""Offloading a stuck task to a free CLI agent, as a supervised subprocess.

The local roster is a queue on one 16 GB card: a 14B coder is cold for 20-60 s
and can still miss three times in a row. Free CLI agents are the pressure valve.
`opencode run "<prompt>"` is non-interactive and prints its reply, so the builder
can hand off what it cannot land and come back with text.

Three rules make that safe rather than magical:

1. **A child process, not a peer.** argv only (never a shell), stdin closed so a
   TUI cannot hang waiting for a terminal, a hard timeout that kills the process
   group, and a working directory restricted to roots the owner listed.
2. **A filtered environment.** The child gets PATH, HOME, locale and XDG paths.
   The Telegram token, payment secret, Sheets secret and Alpaca keys are not
   inherited, so a third-party agent cannot read Faraday's money channels by
   accident. The one credential a provider *is* given comes from the machine-local
   `offload.secrets_file`, and only under a name that provider lists.
3. **Output is not trusted.** `run()` returns `verified: None` and
   `requires_verification: true`. A diff from a CLI agent is more generated code
   and still has to pass `verifier_gate` before anything is delivered.

`freebuff` is an interactive TUI with no headless flag (CodebuffAI/freebuff#947),
so it runs in `mode: tty`: the agent is spawned on a pseudo-terminal, the prompt
is typed into it, and its output is watched until it prints a completion marker.
That is the same session a person would have, minus the screen. Completion is a
marker rather than an inference - a quiet pty means "quiet", not "done" - and a
run that goes idle without the marker is reported as partial, not as success.

One provider is a single point of failure: free tiers run out, a login expires, a
binary is missing on a fresh hub. `provider: auto` walks `offload.chain` and stops
at the first run that completes, so the builder always has somewhere to hand a
stuck task. Only free clients are in the default chain, and every batch
one runs read-only: the gate approves code, not the CLI.

A serial walk spends one provider's quota before learning the next one was free,
so `run_parallel()` puts the same brief to several agents at once.
`strategy: race` reports the first reply that completes and `gather` returns every
reply for comparison; both still count each run against the daily cap, and every
reply remains unverified text. The workers are joined before returning, so a
race costs the slowest provider's timeout rather than silently leaving an agent
writing into the working tree after the caller has moved on.
"""
from __future__ import annotations

import codecs
import contextlib
import contextvars
import difflib
import hashlib
import json
import os
import pty
import re
import select
import shutil
import signal
import statistics
import sys
import subprocess
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import active_agents
from . import config as config_mod
from . import helper_state
from . import quota_pools
from . import helper_overrides as helper_overrides_mod
from . import usage_widget as usage_widget_mod
from . import watchlog

REPO_ROOT = Path(__file__).resolve().parent.parent
MODES = ("batch", "tty", "interactive")
HANDOFFS = ("brief", "paste")
# A proposer either returns a unified diff or the complete replacement content.
# Local models are much better at the latter; Faraday synthesizes the patch.
PROPOSALS = ("diff", "file")
STRATEGIES = ("race", "gather")
PROMPT_TOKEN = "{prompt}"
CWD_TOKEN = "{cwd}"
BRIEF_TOKEN = "{brief}"
INSTRUCTION_TOKEN = "{instruction}"
KNOWN_TASKS = ("implement", "review", "visual", "research", "mechanical", "integration")
TOKEN_RE = re.compile(r"\{(prompt|cwd|brief|instruction|venv_bin)\}")
# What a brief provider is told on argv (or typed at it). Deliberately does not
# contain a literal "BLOCKED:" line: a tty echoes this text back, and the blocker
# scan must not match its own instruction.
BRIEF_INSTRUCTION = (
    f"Read the file {BRIEF_TOKEN} and follow its instructions exactly. "
    "Do not ask questions, do not wait for input, and do not request approval; "
    "if you cannot finish, stop and print one final line starting with the word "
    "BLOCKED and a colon, then the reason."
)
BLOCKER_RE = re.compile(r"^[ \t]*BLOCKED:[ \t]*(\S.*)$", re.MULTILINE | re.IGNORECASE)
DEFAULT_DONE_MARKER = "FARADAY_DONE"
# A TUI redraws with CSI/OSC sequences; the transcript is the readable text.
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
OSC_RE = re.compile(r"\x1b\][^\x07]*(?:\x07|\x1b\\)")
STDOUT_HEAD = 16_000
STDERR_TAIL = 4_000
PROBE_TIMEOUT_S = 3.0
INSTALL_TIMEOUT_S = 600.0
DEFAULT_TIMEOUT_S = 300.0
DEFAULT_MAX_PROMPT_CHARS = 12_000
DEFAULT_SECRETS_FILE = "~/.config/faraday/secrets.env"
DEFAULT_COOLDOWN_S = 300.0
CANCEL_MODES = ("never", "read_only")
QUOTA_RE = re.compile(r"(429|quota|rate[ _-]?limit)", re.IGNORECASE)
RETRY_MS_RE = re.compile(r"retryDelayMs[\"']?\s*[:=]\s*(\d+)", re.IGNORECASE)
RETRY_IN_RE = re.compile(r"retry in\s+(\d+)", re.IGNORECASE)
AUTH_PATTERNS = (
    re.compile(r"authentication required", re.IGNORECASE),
    re.compile(r"please (visit|set).*(log ?in|auth)", re.IGNORECASE),
    re.compile(r"not (logged|signed) in", re.IGNORECASE),
    re.compile(r"login required", re.IGNORECASE),
    re.compile(r"unauthori[sz]ed", re.IGNORECASE),
    re.compile(r"invalid api key", re.IGNORECASE),
    re.compile(r"api key (is )?(missing|not set|invalid)", re.IGNORECASE),
    re.compile(r"set an auth method", re.IGNORECASE),
)
# A provider CLI that dies on a network blip (measured 2026-11-28: OpenCode, "EPROTO:
# The TLS handshake failed", twice in one task) is retried, not written off. Only these
# transport errors count; a real failure, a timeout and a cancel never retry.
TRANSIENT_RE = re.compile(
    r"(EPROTO|TLS handshake|ECONNRESET|ETIMEDOUT|EAI_AGAIN|ENETUNREACH|socket hang up"
    r"|fetch failed|502 Bad Gateway|503 Service Unavailable)",
    re.IGNORECASE,
)
TRANSIENT_BACKOFF_S = (5.0, 15.0)
# Which attempt of one logical run is being logged: a retry is a new transcript but not a new run
# against the daily cap (one brief costs one run however many network blips it survived).
_ATTEMPT: contextvars.ContextVar[int] = contextvars.ContextVar("offload_attempt", default=1)
TRANSIENT_NOTE = (
    "\n\nNote: the previous attempt of this task stopped on a network error partway. The "
    "working tree may already hold part of the work. Check its current state first and do not "
    "redo what is finished."
)
_MODEL_GONE = re.compile(
    r"(?i)^(?:error:|\w*ModelNotFoundError:).*\b(?:unknown model:? ['\"]?(?P<a>[\w./:-]+)"
    r"|model ['\"]?(?P<b>[\w./:-]+)['\"]? (?:is )?not (?:found|recognized))"
)
LOGIN_RETRY_S = 1800.0  # a "needs sign-in" flag lapses after this, so a provider the owner has since signed in to is tried again
AUTH_SCAN_MAX_CHARS = 2000  # a bare auth error is short; a long failed run's output can mention "Unauthorized" for other reasons
AUTH_SECRET_RE = re.compile(
    r"(?i)(api[\s_-]?key|access[\s_-]?token|password|secret)\s*[:=]\s*\S+"
)

# Everything the child may inherit unless its provider entry adds more. Secrets
# are absent by construction: this is an allowlist, so a new FARADAY_* variable
# is not leaked to a third-party agent the day it is added.
BASE_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "TERM",
    "SYSTEMROOT",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)


class OffloadError(RuntimeError):
    """The provider is unknown, interactive, misconfigured, or the cwd is out of bounds."""


def _compiles(pattern: Any) -> bool:
    try:
        re.compile(str(pattern))
    except re.error as exc:
        raise OffloadError(f"give_up_on pattern {pattern!r} is not valid: {exc}") from exc
    return bool(str(pattern))


@dataclass(frozen=True)
class Provider:
    """One configured CLI agent."""

    name: str
    mode: str
    command: tuple[str, ...]
    # "brief" hands over a Markdown file (the prompt is not on argv); "paste"
    # puts the prompt itself in the command, for a client that cannot read files.
    handoff: str = "paste"
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS
    probe_args: tuple[str, ...] = ("--version",)
    produces_code: bool = True
    env_allow: tuple[str, ...] = ()
    # Child variable -> key in the secrets file, for a CLI that only honours one
    # fixed variable name. Two Google accounts can then run as two providers.
    env_from: tuple[tuple[str, str], ...] = ()
    # Which vendor quota this provider spends. A fan-out uses one provider per
    # family by default: two accounts on one vendor share a limit and fail
    # together, so their agreement is worth less than two vendors converging.
    family: str = ""
    # What a task may require of this provider before it is routed at all:
    # `vision`, `code`, `write`, `tools`, `local`, `interactive`. Declared in
    # config rather than inferred from a family name, because the same vendor
    # ships a chat CLI and an editing CLI.
    capabilities: tuple[str, ...] = ()
    # What this provider is good and bad at, as task kinds (KNOWN_TASKS). A hint
    # that reorders routing for a task; it never removes a provider. Each claim
    # carries its evidence in `notes`, per the project's measured-claims rule.
    strengths: tuple[str, ...] = ()
    weak_at: tuple[str, ...] = ()
    # True only when the CLI provably cannot edit (e.g. `--approval-mode plan`).
    # A loser that cannot write may be cancelled the moment another answers.
    read_only: bool = False
    # Set when the provider's terms forbid being driven by another program. A blocked
    # provider is never launched, however it is reached.
    blocked_reason: str = ""
    # Local models have no vendor quota. Their runs neither spend nor are blocked
    # by max_runs_per_day, which exists for the free cloud CLIs.
    # True when the provider runs a model on this machine's GPU even though its `family` names a
    # vendor (family is the quota/diversity identity, not where it executes). Such a run takes the GPU
    # lease and is counted against the GPU budget, like `family: local`.
    local_gpu: bool = False
    counts_against_cap: bool = True
    optional: bool = False
    # "diff" asks for one unified diff; "file" asks for complete files, which
    # Faraday turns into a patch. Only the proposer uses this; reviews stay diff.
    proposal: str = "diff"
    # How to provision the CLI on a machine that does not have it yet. argv, not a
    # shell string, so `offload --install-missing` runs exactly what is written here.
    install: tuple[str, ...] = ()
    notes: str = ""
    # tty mode: how long to let the TUI paint before typing, how long a silent
    # pty may be before it counts as stalled, and what the agent prints when done.
    startup_s: float = 3.0
    idle_s: float = 90.0
    done_marker: str = DEFAULT_DONE_MARKER
    submit_suffix: str = "\r"
    exit_keys: str = "\x03"
    login_hint: str = ""
    tier: str = ""
    # Patterns in its stderr that mean it will never answer: some CLIs print that the account is
    # empty and then wait for it to refill (measured 2026-12-01: OpenCode, until our own timeout).
    give_up_on: tuple[str, ...] = ()
    json_stdout: str = ""
    usage_file_flag: str = ""
    zero_retention: bool = False

    @property
    def binary(self) -> str:
        return self.command[0]

    # The adapter protocol's two operations. They delegate to the one router
    # implementation rather than growing a second probe or a second kill.
    def probe(self, cfg: dict[str, Any], *, timeout_s: float = 8.0) -> dict[str, Any]:
        from . import router as router_mod

        return router_mod.probe(cfg, self.name, timeout_s=timeout_s)

    def cancel(self, process: Any) -> bool:
        from . import router as router_mod

        return router_mod.cancel(process)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
def _offload_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = config_mod.get(cfg, "offload", default={}) or {}
    if not isinstance(node, dict):
        raise OffloadError("offload config must be a mapping")
    return node


def enabled(cfg: dict[str, Any]) -> bool:
    return bool(_offload_cfg(cfg).get("enabled", True))


def _task_list(name: str, key: str, raw: Any) -> tuple[str, ...]:
    items = tuple(str(item).strip().lower() for item in (raw or []) if str(item).strip())
    unknown = [item for item in items if item not in KNOWN_TASKS]
    if unknown:
        raise OffloadError(
            f"provider {name}: {key} names unknown task {', '.join(unknown)} "
            f"(known: {', '.join(KNOWN_TASKS)})"
        )
    return items


def providers(cfg: dict[str, Any]) -> dict[str, Provider]:
    """Parse `offload.providers`. A batch command must contain `{prompt}`."""
    specs = _offload_cfg(cfg).get("providers") or []
    if not isinstance(specs, list):
        raise OffloadError("offload.providers must be a list")
    parsed: dict[str, Provider] = {}
    for spec in specs:
        if not isinstance(spec, dict):
            raise OffloadError("each offload provider must be a mapping")
        name = str(spec.get("name") or "").strip()
        if not name:
            raise OffloadError("an offload provider has no name")
        if name in parsed:
            raise OffloadError(f"offload provider '{name}' is declared twice")
        mode = str(spec.get("mode") or "batch").strip().lower()
        if mode not in MODES:
            raise OffloadError(f"provider {name}: mode must be one of {', '.join(MODES)}")
        command = tuple(str(part) for part in (spec.get("command") or ()))
        if not command:
            raise OffloadError(f"provider {name}: command is empty")
        handoff = str(spec.get("handoff") or "paste").strip().lower()
        if handoff not in HANDOFFS:
            raise OffloadError(f"provider {name}: handoff must be one of {', '.join(HANDOFFS)}")
        proposal = str(spec.get("proposal") or "diff").strip().lower()
        if proposal not in PROPOSALS:
            raise OffloadError(
                f"provider {name}: proposal must be one of {', '.join(PROPOSALS)}"
            )
        if mode == "batch" and not any(
            token in part
            for part in command
            for token in (PROMPT_TOKEN, BRIEF_TOKEN, INSTRUCTION_TOKEN)
        ):
            raise OffloadError(
                f"provider {name}: a batch command must contain {PROMPT_TOKEN}, "
                f"{BRIEF_TOKEN} or {INSTRUCTION_TOKEN}, otherwise the prompt is never sent"
            )
        env_from_spec = spec.get("env_from") or {}
        if not isinstance(env_from_spec, dict):
            raise OffloadError(
                f"provider {name}: env_from must be a mapping of child variable to secret key"
            )
        login_hint = spec.get("login_hint", "")
        if login_hint is None:
            login_hint = ""
        if not isinstance(login_hint, str):
            raise OffloadError(f"provider {name}: login_hint must be a string")
        probe = spec.get("probe")
        # A fix the owner confirmed on Dashboard -> System sits beside the config, not in it.
        command, blocked_reason = helper_overrides_mod.apply(
            name, command, str(spec.get("blocked_reason") or "").strip()[:300]
        )
        parsed[name] = Provider(
            name=name,
            mode=mode,
            command=command,
            handoff=handoff,
            timeout_s=float(spec.get("timeout_s", DEFAULT_TIMEOUT_S)),
            max_prompt_chars=int(spec.get("max_prompt_chars", DEFAULT_MAX_PROMPT_CHARS)),
            probe_args=tuple(str(part) for part in probe) if isinstance(probe, list) else ("--version",),
            produces_code=bool(spec.get("produces_code", True)),
            env_allow=tuple(
                str(item) for item in (spec.get("env_allow") or []) if isinstance(item, str)
            ),
            env_from=tuple(
                (str(target), str(source)) for target, source in env_from_spec.items()
            ),
            family=str(spec.get("family") or ""),
            capabilities=tuple(
                str(item).strip().lower()
                for item in (spec.get("capabilities") or [])
                if isinstance(item, str) and item.strip()
            ),
            strengths=_task_list(name, "strengths", spec.get("strengths")),
            weak_at=_task_list(name, "weak_at", spec.get("weak_at")),
            read_only=bool(spec.get("read_only", False)),
            blocked_reason=blocked_reason,
            local_gpu=bool(spec.get("local_gpu", False)),
            counts_against_cap=bool(spec.get("counts_against_cap", True)),
            optional=bool(spec.get("optional", False)),
            proposal=proposal,
            install=tuple(str(item) for item in (spec.get("install") or ())),
            login_hint=login_hint[:200],
            notes=str(spec.get("notes") or ""),
            startup_s=float(spec.get("startup_s", 3.0)),
            idle_s=float(spec.get("idle_s", 90.0)),
            give_up_on=tuple(str(item) for item in spec.get("give_up_on") or () if _compiles(item)),
            done_marker=str(spec.get("done_marker", DEFAULT_DONE_MARKER)),
            submit_suffix=str(spec.get("submit_suffix", "\r")),
            exit_keys=str(spec.get("exit_keys", "\x03")),
            tier=str(spec.get("tier") or "").strip().lower(),
            json_stdout=str(spec.get("json_stdout") or "").strip().lower(),
            usage_file_flag=str(spec.get("usage_file_flag") or "").strip(),
            zero_retention=bool(spec.get("zero_retention", False)),
        )
    if not parsed:
        raise OffloadError("no offload providers are configured")
    return parsed


# --------------------------------------------------------------------------
# Planning and bounds
# --------------------------------------------------------------------------
def _brief_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _offload_cfg(cfg).get("brief") or {}
    if not isinstance(node, dict):
        raise OffloadError("offload.brief must be a mapping")
    return node


def _brief_enabled(cfg: dict[str, Any]) -> bool:
    return bool(_brief_cfg(cfg).get("enabled", True))


def _brief_keep(cfg: dict[str, Any]) -> bool:
    """Kept briefs are archived. Otherwise they live in TMPDIR and are deleted."""
    return bool(_brief_cfg(cfg).get("keep", False))


def _validate_prompt(provider: Provider, prompt: str) -> str:
    text = (prompt or "").strip()
    if not text:
        raise OffloadError("an offload needs a prompt")
    if len(text) > provider.max_prompt_chars:
        raise OffloadError(
            f"prompt is {len(text)} chars, the {provider.name} cap is "
            f"{provider.max_prompt_chars}. Summarise the failure before offloading; "
            "a whole repository is not a prompt."
        )
    return text


def plan(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    *,
    cwd: str | None = None,
    brief: str | os.PathLike[str] | None = None,
) -> list[str]:
    """The exact argv that will run. Raises rather than building something unrunnable."""
    known = providers(cfg)
    provider = known.get(name)
    if provider is None:
        raise OffloadError(
            f"unknown offload provider '{name}' (configured: {', '.join(sorted(known)) or 'none'})"
        )
    if provider.mode == "interactive":
        detail = (provider.notes or "no scriptable mode").rstrip(".")
        raise OffloadError(
            f"'{name}' is configured as interactive and is refused: {detail}. "
            "Use mode: tty for a TUI, or mode: batch for a headless client."
        )
    text = _validate_prompt(provider, prompt)
    wants_file = any(
        token in part for part in provider.command for token in (BRIEF_TOKEN, INSTRUCTION_TOKEN)
    )
    if wants_file and brief is None and not _brief_enabled(cfg):
        raise OffloadError(
            f"'{name}' is handed a brief file, but offload.brief.enabled is false. "
            f"Turn the brief back on, or give this provider a {PROMPT_TOKEN} command."
        )
    brief_path = str(brief) if brief is not None else "<brief.md>"
    # One pass over the command: a prompt containing "{cwd}" must not be re-read
    # as a token, and the brief path must survive expansion untouched.
    values = {
        "prompt": text,
        "cwd": str(cwd or ""),
        "brief": brief_path,
        # The running interpreter's directory: lets a provider's allow-list name
        # this project's python/pytest/ruff without a path written into config.
        "venv_bin": str(Path(sys.executable).parent),
        "instruction": BRIEF_INSTRUCTION.replace(BRIEF_TOKEN, brief_path),
    }
    return [TOKEN_RE.sub(lambda match: values[match.group(1)], part) for part in provider.command]


def brief_text(prompt: str, *, workdir: Path, marker: str = "") -> str:
    """The whole task as a file: rules, context, and the no-questions contract."""
    finish = (
        f"Print this exact line last, on its own line: {marker}"
        if marker
        else "End with a short summary of what you changed."
    )
    return f"""# Faraday offload brief

You are a coding agent running one supervised task for Project Faraday. Work only
inside `{workdir}`. This file is the entire request; there is nobody to talk to.

## Task

{prompt.strip()}

## Rules

- **Do not ask questions and do not wait for input.** Nothing will answer. A
  question is a failed run, not a conversation.
- **Do not request approval you cannot get.** If an action needs a confirmation
  and none is coming, stop instead of waiting for it.
- Stay inside `{workdir}`. Do not touch `.git` remotes, deploy anything, or read
  secrets, payment keys or `faraday.db`.
- Do not commit, push or open a pull request. Propose the change; Faraday's
  verification gate decides what lands.
- Make the smallest change that finishes the task. No new dependencies.

## Finishing

{finish}

If you cannot finish, stop and make your last line exactly:

BLOCKED: <one sentence saying what you would need>
"""


def _brief_subdir(cfg: dict[str, Any]) -> str:
    return str(_brief_cfg(cfg).get("dir") or "").strip()


def write_brief(cfg: dict[str, Any], body: str, *, workdir: Path | None = None) -> Path:
    """Write this run's brief, inside the workspace when that is configured.

    A CLI that sandboxes reads to the workspace refuses a brief in TMPDIR
    ("resolves outside the allowed workspace directories"), so `offload.brief.dir`
    puts it under the working tree instead - gitignored, and removed with the run
    unless `keep` is on.
    """
    configured = _brief_subdir(cfg)
    if configured and workdir is not None:
        directory = workdir / configured
    elif _brief_keep(cfg):
        directory = config_mod.data_dir(cfg) / "logs" / "offload" / "briefs"
    else:
        directory = Path(tempfile.mkdtemp(prefix="faraday-brief-"))
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    path = directory / f"brief-{stamp}.md"
    path.write_text(body, encoding="utf-8")
    return path


def _discard_brief(cfg: dict[str, Any], path: Path | None) -> None:
    """A brief is input, not a log: it contains the prompt, so it is not kept."""
    if path is None or _brief_keep(cfg):
        return
    with contextlib.suppress(OSError):
        path.unlink()
    # A workspace brief leaves two directories behind (.faraday/briefs); only the
    # ones this runner created are removed, and only while they are empty.
    for parent in (path.parent, path.parent.parent):
        if parent.name in ("briefs", ".faraday"):
            with contextlib.suppress(OSError):
                parent.rmdir()


def _brief_lines(ignore: str) -> set[str]:
    return {line.strip() for line in (ignore or "").splitlines() if line.strip()}


def find_blocker(text: str, *, ignore: str | None = None) -> str | None:
    """The last `BLOCKED: ...` line the agent wrote - not the brief's own example.

    An agent that echoes the brief it was given reprints the `BLOCKED:` example
    verbatim; without `ignore` that reads as a blocker before any work happened.
    """
    skip = _brief_lines(ignore or "")
    for line in reversed((text or "").splitlines()):
        stripped = line.strip()
        if not stripped or stripped in skip:
            continue
        match = BLOCKER_RE.match(stripped)
        if match:
            return match.group(1).strip()[:400]
    return None


def resolve_chain(cfg: dict[str, Any], override: Sequence[str] | None = None) -> list[str]:
    """The provider order `auto` walks. Unknown names are a config error, not a skip."""
    known = providers(cfg)
    if override is not None:
        names = [str(entry) for entry in override]
    else:
        configured = _offload_cfg(cfg).get("chain")
        names = [str(entry) for entry in configured] if configured else list(known)
    if not names:
        raise OffloadError("offload.chain is empty")
    unknown = [entry for entry in names if entry not in known]
    if unknown:
        raise OffloadError(
            f"offload.chain names unknown providers: {', '.join(unknown)} "
            f"(configured: {', '.join(sorted(known))})"
        )
    # A provider whose terms forbid automated use is never part of a walk.
    names = [entry for entry in names if not known[entry].blocked_reason]
    if not names:
        raise OffloadError("offload.chain has no usable provider")
    return names


def _cwd_roots(cfg: dict[str, Any]) -> list[Path]:
    configured = _offload_cfg(cfg).get("cwd_roots") or ["."]
    roots: list[Path] = []
    for entry in configured:
        candidate = Path(str(entry)).expanduser()
        roots.append(candidate if candidate.is_absolute() else (REPO_ROOT / candidate))
    return [root.resolve() for root in roots]


def resolve_cwd(cfg: dict[str, Any], cwd: str | None = None) -> Path:
    """A working directory inside the roots the owner allowed, or a refusal."""
    target = Path(cwd).expanduser() if cwd else REPO_ROOT
    if not target.is_absolute():
        target = REPO_ROOT / target
    target = target.resolve()
    roots = _cwd_roots(cfg)
    if not any(target == root or target.is_relative_to(root) for root in roots):
        allowed = ", ".join(str(root) for root in roots)
        raise OffloadError(
            f"cwd {target} is outside the allowed offload roots ({allowed}). "
            f"Add it to offload.cwd_roots deliberately; the {config_mod.SITE_LABEL} is not one by default."
        )
    if not target.is_dir():
        raise OffloadError(f"cwd {target} is not a directory")
    return target


def safe_env(provider: Provider | None = None, base: dict[str, str] | None = None) -> dict[str, str]:
    """The child's whole environment: allowlisted, never inherited wholesale."""
    source = base if base is not None else os.environ
    allowed = set(BASE_ENV)
    if provider is not None:
        allowed.update(provider.env_allow)
    return {key: value for key, value in source.items() if key in allowed}


def secrets_path(cfg: dict[str, Any]) -> Path:
    """Where this machine's provider credentials live. Outside the repo by default."""
    configured = _offload_cfg(cfg).get("secrets_file") or DEFAULT_SECRETS_FILE
    candidate = Path(str(configured)).expanduser()
    return candidate if candidate.is_absolute() else (REPO_ROOT / candidate)


def read_secrets(cfg: dict[str, Any]) -> dict[str, str]:
    """KEY=VALUE pairs from the secrets file. A missing file simply means none.

    The file is machine-local (mode 600) because a key in `config.yaml` would be
    committed, and a key on argv would show up in `ps` and in a transcript.
    """
    try:
        text = secrets_path(cfg).read_text(encoding="utf-8")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key:
            found[key] = value.strip().strip("'\"")
    return found


def missing_env(
    provider: Provider,
    secrets: dict[str, str],
    base: dict[str, str] | None = None,
) -> list[str]:
    """Names this provider needs that neither the environment nor the file supplies."""
    source = os.environ if base is None else base
    available = set(source) | set(secrets)
    missing = [name for name in provider.env_allow if name not in available]
    for target, secret_key in provider.env_from:
        if target not in available and secret_key not in secrets:
            missing.append(secret_key)
    return missing


def child_env(
    cfg: dict[str, Any], provider: Provider, base: dict[str, str] | None = None
) -> dict[str, str]:
    """The child's environment: the allowlist, then the secrets it may see.

    The process environment wins, so an exported variable overrides the file; only
    names this provider lists are filled from it, so the file being readable does
    not hand one agent another's key. `env_from` renames on the way in, which is
    how a second Google account reaches a CLI that accepts exactly one name.
    """
    env = safe_env(provider, base)
    secrets = read_secrets(cfg)
    if not secrets:
        return env
    for name in provider.env_allow:
        if name not in env and name in secrets:
            env[name] = secrets[name]
    for target, source in provider.env_from:
        value = secrets.get(source)
        if value:
            env[target] = value
    return env


def _policy_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _offload_cfg(cfg).get("policy") or {}
    if not isinstance(node, dict):
        raise OffloadError("offload.policy must be a mapping")
    return node


def policy_enabled(cfg: dict[str, Any]) -> bool:
    return bool(_policy_cfg(cfg).get("enabled", True))


def policy_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _policy_cfg(cfg)
    try:
        cooldown = float(node.get("cooldown_s", DEFAULT_COOLDOWN_S))
        demote = int(node.get("demote_after_failures", 2))
    except (TypeError, ValueError) as exc:
        raise OffloadError("offload.policy values must be numbers") from exc
    return {"cooldown_s": max(0.0, cooldown), "demote_after_failures": max(1, demote)}


def state_path(cfg: dict[str, Any], log_dir: str | os.PathLike[str] | None = None) -> Path:
    """Provider health lives beside the log directory, not inside it.

    Inside would put a non-transcript `.json` where `usage()` and `scoreboard()`
    glob, and a state file would be read back as a run.
    """
    return _log_dir(cfg, log_dir).parent / "provider-state.json"


def load_state(cfg: dict[str, Any], log_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(state_path(cfg, log_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_state(
    cfg: dict[str, Any],
    state: dict[str, Any],
    log_dir: str | os.PathLike[str] | None = None,
) -> None:
    """Best effort: health bookkeeping must never fail a run."""
    path = state_path(cfg, log_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        return


def quota_retry_after_s(text: str) -> float | None:
    """How long the provider itself asked us to wait, read from its own error."""
    if re.search(r"(?i)\bmonthly (?:quota|limit)\b", text or ""):
        return 43_200.0  # it will not be back in minutes: look again in half a day
    body = text or ""
    milliseconds = RETRY_MS_RE.search(body)
    if milliseconds:
        return max(1.0, float(milliseconds.group(1)) / 1000.0)
    seconds = RETRY_IN_RE.search(body)
    if seconds:
        return max(1.0, float(seconds.group(1)))
    return None


def _auth_failure_line(result: dict[str, Any], sensitive: Sequence[str] = ()) -> str | None:
    """Return a short, redacted authentication diagnostic for a failed run."""
    if result.get("ok") or result.get("timed_out") or result.get("cancelled"):
        return None
    text = "\n".join(str(result.get(key) or "") for key in ("stdout", "stderr"))
    if len(text) > AUTH_SCAN_MAX_CHARS:
        return None
    for line in text.splitlines():
        if not any(pattern.search(line) for pattern in AUTH_PATTERNS):
            continue
        safe_line = line
        for value in sensitive:
            if value:
                safe_line = safe_line.replace(value, "[redacted]")
        safe_line = AUTH_SECRET_RE.sub(r"\1=[redacted]", safe_line)
        return safe_line[:100]
    return None


def looks_rate_limited(result: dict[str, Any]) -> bool:
    """A failed run whose own words say "quota" or "429"."""
    if result.get("ok"):
        return False
    text = "\n".join(
        str(result.get(key) or "") for key in ("reason", "stderr", "stdout")
    )
    return bool(QUOTA_RE.search(text))


def _cooldown_remaining(entry: dict[str, Any], now: datetime) -> float:
    stamp = entry.get("cooldown_until")
    if not stamp:
        return 0.0
    try:
        until = datetime.fromisoformat(str(stamp))
    except ValueError:
        return 0.0
    return max(0.0, (until - now).total_seconds())


def _siblings(cfg: dict[str, Any], name: str) -> list[str]:
    """The other helpers that spend the same account, from `offload.pools`."""
    try:
        pools = quota_pools.configured_pools(cfg).values()
    except (AttributeError, TypeError, ValueError):
        return []
    found = {other for spec in pools if name in spec["providers"] for other in spec["providers"]}
    return sorted(found - {name})


def _rest_siblings(
    cfg: dict[str, Any], node: dict[str, Any], name: str, moment: datetime, wait: float
) -> None:
    """An empty account is empty for every helper on it: none is tried until it may be back."""
    for sibling in _siblings(cfg, name):
        other = node.setdefault(sibling, {})
        if _cooldown_remaining(other, moment) < wait:
            until = moment + timedelta(seconds=wait)
            other["cooldown_until"] = until.isoformat()
        other["out_of_quota"] = True


def record_outcome(
    cfg: dict[str, Any],
    result: dict[str, Any],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Remember what this provider just did, so the next fan-out spends better.

    A rate limit becomes a cooldown (the provider's own retry hint when it gave
    one), a success clears it, and latency is smoothed so a chain can be ordered
    by what happened rather than by what the config hoped.
    """
    if not policy_enabled(cfg):
        return {}
    if result.get("cancelled"):
        # Faraday stopped this run itself because a peer answered. That says
        # nothing about the provider, so it must not demote it.
        return {}
    try:
        settings = policy_settings(cfg)
    except OffloadError:
        return {}
    state = load_state(cfg, log_dir)
    providers_node = state.setdefault("providers", {})
    name = str(result.get("provider") or "unknown")
    entry = providers_node.setdefault(name, {})
    moment = now or datetime.now(UTC)
    entry["last_run"] = moment.isoformat()
    latency = int(result.get("duration_ms") or 0)
    if latency:
        previous = entry.get("latency_ms")
        entry["latency_ms"] = (
            round(0.6 * float(previous) + 0.4 * latency) if previous else latency
        )
    if result.get("ok"):
        entry["failures"] = 0
        entry["last_ok"] = moment.isoformat()
        entry.pop("cooldown_until", None)
        entry.pop("needs_login", None)
        entry.pop("out_of_quota", None)
        for sibling in _siblings(cfg, name):
            other = providers_node.get(sibling)
            if isinstance(other, dict) and other.get("out_of_quota"):
                other.pop("cooldown_until", None)  # the account they share answered, so it is not empty
                other.pop("out_of_quota", None)
        entry.pop("needs_login_at", None)
    else:
        entry["failures"] = int(entry.get("failures") or 0) + 1
        if str(result.get("reason") or "").startswith("needs sign-in: "):
            entry["needs_login"] = True
            entry["needs_login_at"] = moment.isoformat()
        said = helper_state.out_of_quota_line(result)
        empty = said is not None
        if empty or looks_rate_limited(result):
            text = "\n".join(
                str(result.get(key) or "") for key in ("stderr", "stdout")
            )
            hinted = quota_retry_after_s(text)
            # "Monthly quota" inside a reply is not the account speaking: only its last error line is.
            trusted = hinted is not None and hinted <= helper_state.HINT_MAX_S
            wait = hinted if trusted else settings["cooldown_s"]
            if said is not None:
                wait = helper_state.rest_s(said)
            entry["cooldown_until"] = (moment + timedelta(seconds=wait)).isoformat()
            entry["out_of_quota"] = empty
            entry["quota"] = int(entry.get("quota") or 0) + 1
            if empty:
                _rest_siblings(cfg, providers_node, name, moment, wait)
    save_state(cfg, state, log_dir)
    return entry


def _login_lapsed(entry: dict[str, Any], moment: datetime) -> bool:
    """True when a needs-sign-in flag is older than LOGIN_RETRY_S (or undated), so the provider gets another try."""
    try:
        flagged = datetime.fromisoformat(str(entry.get("needs_login_at") or ""))
    except ValueError:
        return True
    if flagged.tzinfo is None:
        flagged = flagged.replace(tzinfo=UTC)
    return (moment - flagged).total_seconds() >= LOGIN_RETRY_S


def provider_health(
    cfg: dict[str, Any],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Each provider's current cooldown, consecutive failures and latency."""
    moment = now or datetime.now(UTC)
    state = load_state(cfg, log_dir).get("providers") or {}
    health: dict[str, dict[str, Any]] = {}
    if not isinstance(state, dict):
        return health
    for name, entry in state.items():
        if not isinstance(entry, dict):
            continue
        health[str(name)] = {
            "cooldown_s": int(_cooldown_remaining(entry, moment)),
            "failures": int(entry.get("failures") or 0),
            "latency_ms": entry.get("latency_ms"),
            "quota": int(entry.get("quota") or 0),
            "out_of_quota": bool(entry.get("out_of_quota")),
            "needs_login": bool(entry.get("needs_login")) and not _login_lapsed(entry, moment),
        }
    return health


def apply_policy(
    cfg: dict[str, Any],
    names: Sequence[str],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Order the chain by what just happened, and label who was moved.

    Healthy first, demoted next, a provider in a cooldown the provider itself
    asked for last. If every provider is unhealthy the configured order is kept: a
    stale opinion must not make the runner refuse to try anything at all.
    """
    ordered = [str(name) for name in names]
    if not policy_enabled(cfg):
        return ordered, {}
    try:
        settings = policy_settings(cfg)
    except OffloadError:
        return ordered, {}
    try:
        used_up = usage_widget_mod.spent(cfg, now=now)
    except Exception:  # noqa: BLE001 - the owner's widget never decides whether anything can be asked
        used_up = {}
    health = provider_health(cfg, log_dir=log_dir, now=now)
    healthy: list[str] = []
    spent: list[str] = []
    demoted: list[str] = []
    cooled: list[str] = []
    needs_login: list[str] = []
    reasons: dict[str, str] = {}
    for name in ordered:
        entry = health.get(name) or {}
        if entry.get("needs_login"):
            needs_login.append(name)
            reasons[name] = (
                f"needs sign-in ({name}); sign in, then run a task to clear this"
            )
        elif entry.get("cooldown_s", 0) > 0:
            cooled.append(name)
            reasons[name] = helper_state.rest_words(entry, now)
        elif entry.get("failures", 0) >= settings["demote_after_failures"]:
            demoted.append(name)
            reasons[name] = f"{entry['failures']} consecutive failures"
        elif said := used_up.get(name) or used_up.get(name.split("-", 1)[0]):
            spent.append(name)
            reasons[name] = said
        else:
            healthy.append(name)
    if not healthy and not spent:
        non_login = [name for name in ordered if name not in needs_login]
        login_reasons = {name: reasons[name] for name in needs_login}
        return non_login + needs_login, login_reasons
    return healthy + demoted + cooled + spent + needs_login, reasons


def _normalise_reply(text: str) -> str:
    """Whitespace-insensitive form, so two agents that agree compare equal."""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in (text or "").splitlines()]
    return "\n".join(line for line in lines if line).strip()


def compare_replies(outcomes: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Whether the agents that answered agree - and no claim beyond that.

    `identical` and `equivalent` name the first reply because the two are the same
    text to a normaliser. `divergent` deliberately names no winner: only the
    verification gate can say which is correct, and picking the fastest one would
    turn an unverified text into an unverified verdict.
    """
    answered = [
        entry
        for entry in (outcomes or [])
        if entry.get("ok") and str(entry.get("stdout") or "").strip()
    ]
    if not answered:
        return {"agreement": "none", "winner": None, "providers": [], "diff": ""}
    names = [str(entry.get("provider") or "unknown") for entry in answered]
    if len(answered) == 1:
        return {"agreement": "single", "winner": names[0], "providers": names, "diff": ""}
    left = _normalise_reply(str(answered[0].get("stdout") or ""))
    right = _normalise_reply(str(answered[1].get("stdout") or ""))
    if left == right:
        return {"agreement": "identical", "winner": names[0], "providers": names, "diff": ""}
    ratio = difflib.SequenceMatcher(None, left, right).ratio()
    diff = "\n".join(
        list(
            difflib.unified_diff(
                left.splitlines(),
                right.splitlines(),
                fromfile=names[0],
                tofile=names[1],
                lineterm="",
                n=2,
            )
        )[:60]
    )[:4000]
    if ratio >= 0.9:
        return {"agreement": "equivalent", "winner": names[0], "providers": names, "diff": diff}
    return {"agreement": "divergent", "winner": None, "providers": names, "diff": diff}


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------
def _probe(provider: Provider) -> str | None:
    if os.environ.get("FARADAY_NO_HELPER_PROBE") == "1":
        return None
    binary = shutil.which(provider.binary)
    if not binary or not provider.probe_args:
        return None
    try:
        result = subprocess.run(
            [binary, *provider.probe_args],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    first = (result.stdout or result.stderr).strip().splitlines()
    return first[0][:80] if first else None


def _allowance(cfg: dict[str, Any]) -> list[str]:
    """What the owner's usage widget says, one plain line each; empty when it is off or not answering."""
    try:
        said = usage_widget_mod.read(cfg)
    except Exception:  # noqa: BLE001 - the owner's widget never decides whether anything can be asked
        return []
    if not said["ok"]:
        return [] if said["reason"] == "off" else [f"usage widget: {said['reason']}"]
    lines = []
    for row in said["rows"]:
        used = row["problem"] or ("no limit" if row["unlimited"] else "not known")
        if not row["problem"] and row["used_percent"] is not None:
            used = f"{row['used_percent']:g}% used ({row['window']})"
        lines.append(f"{row['name']}: {used}{'' if row['fresh'] and not row['old'] else ', an old reading'}")
    return lines



def _helper_state(provider: Any, binary: str | None, health: dict[str, Any]) -> tuple[str, str]:
    """(state, words) for one helper: ready, resting, needs_sign_in, blocked, not_installed or not_scriptable."""
    blocked = getattr(provider, "blocked_reason", "")
    mode = getattr(provider, "mode", "batch")
    if blocked:
        return "blocked", f"blocked: {blocked}"
    if mode == "interactive":
        return "not_scriptable", getattr(provider, "notes", "") or "interactive client: no scriptable entry point"
    if mode == "tty" and _is_windows():
        return "not_scriptable", (
            "tty mode needs a POSIX pty; run this provider on the hub, or drive the "
            "Windows client inside WSL/tmux (freebuff.cmd is a console app either way)"
        )
    if binary is None:
        return "not_installed", f"{provider.binary} is not on PATH"
    if health.get("needs_login"):
        return "needs_sign_in", f"needs sign-in ({provider.name}); sign in, then run a task to clear this"
    if resting := helper_state.rest_words(health):
        return "resting", resting
    if mode == "tty":
        return "ready", "ready (interactive pty; needs the completion marker)"
    return "ready", "ready"


def helper_states(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Each helper's state, cheaply: no helper is started, so the App can ask often."""
    health = provider_health(cfg)
    rows: list[dict[str, Any]] = []
    for provider in providers(cfg).values():
        binary = shutil.which(provider.binary)
        state, reason = _helper_state(provider, binary, health.get(provider.name, {}))
        rows.append(
            {
                "name": provider.name,
                "state": state,
                "reason": reason,
                "installed": binary is not None,
                # What signing in means for this helper: its own program, run once by the owner.
                "command": provider.binary,
                "hint": getattr(provider, "login_hint", "") or "",
            }
        )
    return rows


def doctor(cfg: dict[str, Any]) -> dict[str, Any]:
    """What is installed, what is scriptable, and how much has been spent today."""
    try:
        chain = resolve_chain(cfg)
    except OffloadError:
        chain = []
    secrets = read_secrets(cfg)
    effective, policy_notes = apply_policy(cfg, chain) if chain else ([], {})
    report: dict[str, Any] = {
        "enabled": enabled(cfg),
        "chain": chain,
        "effective_chain": effective,
        "policy_notes": policy_notes,
        "secrets_file": str(secrets_path(cfg)),
        "secrets_present": bool(secrets),
        "health": provider_health(cfg),
        "providers": [],
        "usage": usage(cfg),
        "allowance": _allowance(cfg),
    }
    for provider in providers(cfg).values():
        binary = shutil.which(provider.binary)
        state, reason = _helper_state(provider, binary, report["health"].get(provider.name, {}))
        # A resting helper is still usable: the router skips it until its rest is over.
        usable = state in ("ready", "resting")
        report["providers"].append(
            {
                "name": provider.name,
                "state": state,
                "mode": provider.mode,
                "binary": binary,
                "installed": binary is not None,
                "usable": usable,
                "version": _probe(provider) if binary and not provider.blocked_reason else None,
                "produces_code": provider.produces_code,
                "handoff": provider.handoff,
                "family": provider.family,
                "read_only": provider.read_only,
                "in_chain": provider.name in chain,
                "missing_env": missing_env(provider, secrets),
                "install": " ".join(provider.install),
                "reason": reason,
                "notes": provider.notes,
            }
        )
    return report


def install_missing(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    confirm: Callable[[list[tuple[str, list[str]]]], bool] | None = None,
) -> list[dict[str, Any]]:
    """Provision the configured CLIs that are not on PATH. Explicit call only.

    Best effort on purpose: a hub without npm still bootstraps, and `--doctor`
    reports exactly which binary is still absent rather than pretending.
    """
    reports: list[dict[str, Any]] = []
    if confirm is not None and not dry_run:
        # An installer can be `curl ... | bash`: show every command and let the caller say no
        # before the first one runs.
        pending = [
            (provider.name, list(provider.install))
            for provider in providers(cfg).values()
            if provider.install and shutil.which(provider.binary) is None and not provider.blocked_reason
        ]
        if pending and not confirm(pending):
            return [
                {"provider": name, "installed": False, "ran": False, "declined": True, "argv": argv}
                for name, argv in pending
            ]
    for provider in providers(cfg).values():
        if provider.blocked_reason:
            continue
        if shutil.which(provider.binary) is not None:
            reports.append({"provider": provider.name, "installed": True, "ran": False})
            continue
        argv = list(provider.install)
        if not argv:
            reports.append(
                {
                    "provider": provider.name,
                    "installed": False,
                    "ran": False,
                    "reason": "no install command configured",
                }
            )
            continue
        if dry_run:
            reports.append(
                {
                    "provider": provider.name,
                    "installed": False,
                    "ran": False,
                    "argv": argv,
                    "reason": "dry_run: install command built, nothing executed",
                }
            )
            continue
        started = time.perf_counter()
        try:
            process = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=INSTALL_TIMEOUT_S,
                stdin=subprocess.DEVNULL,
                env=safe_env(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            reports.append(
                {"provider": provider.name, "installed": False, "ran": True, "ok": False,
                 "reason": str(exc)}
            )
            continue
        tail = "\n".join((process.stdout or process.stderr or "").strip().splitlines()[-3:])
        reports.append(
            {
                "provider": provider.name,
                "installed": shutil.which(provider.binary) is not None,
                "ran": True,
                "ok": process.returncode == 0,
                "exit_code": process.returncode,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "tail": tail[:400],
            }
        )
    return reports


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------
def _log_dir(cfg: dict[str, Any], override: str | os.PathLike[str] | None = None) -> Path:
    if override:
        return Path(override)
    return config_mod.data_dir(cfg) / "logs" / "offload"


def _uncapped_names(cfg: dict[str, Any]) -> set[str]:
    """Providers that do not spend the free-CLI daily cap (local models)."""
    specs = _offload_cfg(cfg).get("providers") or []
    return {
        str(spec.get("name") or "").strip()
        for spec in specs
        if isinstance(spec, dict) and not bool(spec.get("counts_against_cap", True))
    }


def usage(
    cfg: dict[str, Any],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Runs recorded today, from the transcripts. Dry runs are not counted.

    `runs` is the number that counts toward the cap, so a local model's runs are
    excluded; `total_runs` still reports everything the scoreboard sees.
    """
    directory = _log_dir(cfg, log_dir)
    day = (now or datetime.now(UTC)).strftime("%Y%m%d")
    files = sorted(directory.glob(f"{day}T*.json")) if directory.is_dir() else []
    by_provider: Counter[str] = Counter()
    uncapped = _uncapped_names(cfg)
    failed = 0
    retries = 0
    capped_runs = 0
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        name = str(payload.get("provider") or "unknown")
        by_provider[name] += 1
        if int(payload.get("attempt") or 1) > 1:
            retries += 1  # seen by the scoreboard, not charged against the cap again
        elif name not in uncapped:
            capped_runs += 1
        if not payload.get("ok"):
            failed += 1
    node = _offload_cfg(cfg)
    return {
        "date": day,
        "retries": retries,
        "runs": capped_runs,
        "total_runs": len(files),
        "uncapped_runs": len(files) - capped_runs,
        "failed": failed,
        "by_provider": dict(by_provider),
        "daily_cap": int(node.get("max_runs_per_day", 0) or 0),
    }


def _transcript_stamp(path: Path) -> datetime | None:
    """The `YYYYmmddTHHMMSS` prefix `_write_transcript` puts on every file."""
    try:
        return datetime.strptime(path.name[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def scoreboard(
    cfg: dict[str, Any],
    *,
    days: int = 7,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Per-provider runs, outcomes and latency from this week's transcripts.

    The point is to tune `offload.chain` with evidence instead of preference: a
    provider that is usually blocked or slow should not be first in line.
    """
    directory = _log_dir(cfg, log_dir)
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(days=max(1, int(days)))
    per_provider: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        stamp = _transcript_stamp(path)
        if stamp is not None and stamp < cutoff:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        per_provider.setdefault(str(payload.get("provider") or "unknown"), []).append(payload)

    def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
        durations = sorted(
            int(record.get("duration_ms") or 0) for record in records if record.get("ran")
        )
        return {
            "runs": len(records),
            "ok": sum(1 for record in records if record.get("ok")),
            "blocked": sum(1 for record in records if record.get("blocked")),
            "timed_out": sum(1 for record in records if record.get("timed_out")),
            "median_ms": int(statistics.median(durations)) if durations else None,
            "p90_ms": durations[min(len(durations) - 1, round(0.9 * (len(durations) - 1)))]
            if durations
            else None,
            "last_reason": str(records[0].get("reason") or "") if records else "",
        }

    providers = {name: summarise(records) for name, records in per_provider.items()}
    total = {
        "runs": sum(entry["runs"] for entry in providers.values()),
        "ok": sum(entry["ok"] for entry in providers.values()),
        "blocked": sum(entry["blocked"] for entry in providers.values()),
    }
    try:
        chain = resolve_chain(cfg)
    except OffloadError:
        chain = []
    return {
        "days": max(1, int(days)),
        "since": cutoff.isoformat(),
        "chain": chain,
        "total": total,
        "providers": providers,
    }


def _truncate(text: str, limit: int, *, keep: str) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    if keep == "head":
        return text[:limit], True
    return text[-limit:], True


def _is_windows() -> bool:
    """One seam, so the platform refusal can be tested off-Windows."""
    return os.name == "nt"


def _kill(process: subprocess.Popen[str]) -> None:
    with contextlib.suppress(OSError):
        if os.name != "nt":
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        else:  # pragma: no cover - Windows has no process groups here
            process.kill()


def _write_transcript(
    directory: Path,
    payload: dict[str, Any],
    prompt: str,
    *,
    store_prompt: bool,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    record = dict(payload)
    if store_prompt:
        record["prompt"] = prompt
    path = directory / f"{stamp}-{payload['provider']}-{payload['prompt_sha256'][:8]}.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def _clean_tty(raw: str) -> str:
    """Readable text from a TUI stream: escapes gone, redraws collapsed.

    A pty's output post-processing turns the child's `\\r\\n` into `\\r\\r\\n`, so
    runs of CR before a LF are normalised first; otherwise every real line looks
    like an empty redraw and the transcript keeps only the echoed prompt.
    """
    text = OSC_RE.sub("", ANSI_RE.sub("", raw))
    text = re.sub(r"\r+\n", "\n", text)
    lines: list[str] = []
    for chunk in text.split("\n"):
        # A lone \r is a repaint: the last segment is what is on screen.
        piece = chunk.split("\r")[-1].rstrip()
        if piece or (lines and lines[-1]):
            lines.append(piece)
    return "\n".join(lines).strip()


def _set_winsize(fd: int, rows: int = 40, cols: int = 120) -> None:
    """Give the TUI a real terminal size, or every layout computes width zero."""
    with contextlib.suppress(OSError, ImportError, AttributeError):
        import fcntl
        import struct
        import termios

        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _flatten(prompt: str) -> str:
    """One line, because a TUI submits on Enter.

    A pasted multi-line prompt becomes a series of follow-up messages in most
    terminal agents, so tty mode sends one line and expects file paths or a
    command rather than a pasted stack trace.
    """
    return " ".join((prompt or "").split())


def _tty_prompt(prompt: str, marker: str, brief: Path | None = None) -> str:
    """The single line typed into the TUI.

    With a brief, only the path and the rules are typed. The task itself lives in
    the file, which is what lets a TUI take a prompt longer than one line.
    """
    if brief is not None:
        text = BRIEF_INSTRUCTION.replace(BRIEF_TOKEN, str(brief))
    else:
        text = _flatten(prompt)
    if marker:
        text = f"{text} When you have completely finished, print exactly {marker} on its own line."
    return text


def _tty_blocker(text: str, sent: str, ignore: str = "") -> str | None:
    """A BLOCKED line the agent printed - never our own instruction or brief."""
    skip = _brief_lines(ignore)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped[:8].upper() != "BLOCKED:" or sent in stripped or stripped in skip:
            continue
        reason = stripped.split(":", 1)[1].strip()
        if reason:
            return reason[:400]
    return None


def _run_tty(
    provider: Provider,
    argv: list[str],
    prompt: str,
    workdir: Path,
    child_env: dict[str, str],
    limit: float,
    marker: str,
    ignore: str = "",
    cancel: threading.Event | None = None,
    on_clean: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Drive an interactive client on a pty and watch it like a person would."""
    if _is_windows():
        raise OffloadError(
            "tty mode needs a POSIX pty. Run this provider on the hub, or drive the "
            "Windows console client inside WSL/tmux."
        )
    started = time.perf_counter()
    master, slave = pty.openpty()
    _set_winsize(slave)
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(workdir),
            env=child_env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        os.close(master)
        os.close(slave)
        raise OffloadError(f"could not start {provider.binary}: {exc}") from exc
    os.close(slave)
    os.set_blocking(master, False)

    buffer = bytearray()
    sent_at: float | None = None
    done = False
    timed_out = False
    idle = False
    cancelled = False
    blocker = ""
    last_data = time.monotonic()
    mirrored = 0

    def mirror() -> None:
        nonlocal mirrored, on_clean
        if on_clean is None:
            return
        lines = _clean_tty(buffer.decode("utf-8", "replace")).splitlines()
        if len(lines) <= mirrored + 1:
            return  # hold the last line: a TUI may still repaint it
        fresh = lines[mirrored:-1]
        mirrored += len(fresh)
        try:
            on_clean("\n".join(fresh) + "\n")
        except Exception:  # noqa: BLE001 - a view must not kill a provider run
            on_clean = None

    try:
        while True:
            now = time.monotonic()
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            if now - started > limit:
                timed_out = True
                break
            if sent_at is None and now - started >= provider.startup_s:
                with contextlib.suppress(OSError):
                    # Enter must be a separate input event: Freebuff's TUI treats a
                    # prompt and \r sent in one pty write as pasted text, leaving
                    # the composer unsubmitted. Measured 2026-11-23 on 0.2.36.
                    os.write(master, prompt.encode("utf-8"))
                    time.sleep(0.15)
                    os.write(master, provider.submit_suffix.encode("utf-8"))
                sent_at = now
                last_data = now
            if sent_at is not None:
                # Both signals are line-anchored: a TUI echoes the instruction back,
                # so a substring match would fire on its own prompt.
                seen = _clean_tty(buffer.decode("utf-8", "replace"))
                if marker and any(line.strip() == marker for line in seen.splitlines()):
                    done = True
                    break
                found = _tty_blocker(seen, prompt, ignore)
                if found:
                    blocker = found
                    break
                if now - last_data >= provider.idle_s:
                    idle = True
                    break
            readable, _, _ = select.select([master], [], [], 0.2)
            if not readable:
                continue
            try:
                chunk = os.read(master, 65_536)
            except OSError:
                break
            if not chunk:
                break
            buffer.extend(chunk)
            last_data = time.monotonic()
            mirror()
    finally:
        if on_clean is not None:
            remaining = _clean_tty(buffer.decode("utf-8", "replace")).splitlines()[mirrored:]
            if remaining:
                with contextlib.suppress(Exception):
                    on_clean("\n".join(remaining) + "\n")
        with contextlib.suppress(OSError):
            os.write(master, provider.exit_keys.encode("utf-8"))
        time.sleep(0.3)
        _kill(process)
        with contextlib.suppress(OSError):
            os.close(master)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)

    duration_ms = int((time.perf_counter() - started) * 1000)
    cleaned, cut = _truncate(
        _clean_tty(buffer.decode("utf-8", "replace")), STDOUT_HEAD, keep="head"
    )
    if cancelled:
        ok, reason = False, "cancelled: another agent answered first (read-only run)"
    elif timed_out:
        ok, reason = False, f"timeout after {limit:.0f}s (tty); process group killed"
    elif blocker:
        ok, reason = False, f"blocked: {blocker}"
    elif idle and not done:
        ok, reason = False, (
            f"idle for {provider.idle_s:.0f}s without the completion marker; output may be "
            "partial, or the client is waiting for an approval it was not given"
        )
    elif not done:
        ok, reason = False, "the pty closed before the completion marker"
    elif not cleaned.strip():
        ok, reason = False, "completed but produced no readable output"
    else:
        ok, reason = True, "completed; output is unverified"
    return {
        "ok": ok,
        "ran": True,
        "reason": reason,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "stdout": cleaned,
        "stderr": "",
        "truncated": cut,
        "done_marker_found": done,
        "blocked": bool(blocker),
        "blocker": blocker or None,
        "cancelled": cancelled,
    }


def run_chain(
    cfg: dict[str, Any],
    prompt: str,
    *,
    chain: Sequence[str] | None = None,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Try each configured free agent in order and stop at the first that completes.

    A missing binary is skipped, a failed or timed-out run falls through, and a
    reached daily cap stops the walk (retrying cannot help until tomorrow).
    """
    report: dict[str, Any] = {
        "ok": False,
        "provider": "auto",
        "ran": False,
        "reason": "",
        "exit_code": None,
        "timed_out": False,
        "duration_ms": 0,
        "argv": [],
        "stdout": "",
        "stderr": "",
        "truncated": False,
        "transcript": None,
        "requires_verification": True,
        "verified": None,
        "prompt_sha256": "",
        "attempts": [],
        "policy": {},
    }
    if not enabled(cfg):
        report["reason"] = "offload_disabled"
        return report
    try:
        names = resolve_chain(cfg, chain)
        resolve_cwd(cfg, cwd)
    except OffloadError as exc:
        report["reason"] = str(exc)
        return report
    if not (prompt or "").strip():
        report["reason"] = "an offload needs a prompt"
        return report

    known = providers(cfg)
    names, notes = apply_policy(cfg, names, log_dir=log_dir, now=now)
    report["policy"] = notes
    attempts: list[dict[str, Any]] = report["attempts"]
    last: dict[str, Any] | None = None
    for name in names:
        if notes.get(name, "").startswith("needs sign-in"):
            attempts.append(
                {"provider": name, "ok": False, "skipped": notes[name]}
            )
            continue
        provider = known[name]
        if shutil.which(provider.binary) is None:
            attempts.append({"provider": name, "ok": False, "skipped": "not installed"})
            continue
        if dry_run:
            # The argv is what the first installed provider would run; the rest are
            # only fallbacks, and printing four argvs hides the one that matters.
            outcome = run(
                cfg,
                name,
                prompt,
                cwd=cwd,
                timeout_s=timeout_s,
                dry_run=True,
                log_dir=log_dir,
                env=env,
                now=now,
            )
            attempts.append({"provider": name, "ok": outcome["ok"], "reason": "dry_run"})
            outcome["attempts"] = attempts
            return outcome
        outcome = run(
            cfg,
            name,
            prompt,
            cwd=cwd,
            timeout_s=timeout_s,
            log_dir=log_dir,
            env=env,
            now=now,
        )
        report["ran"] = report["ran"] or outcome["ran"]
        attempts.append(
            {
                "provider": name,
                "ok": outcome["ok"],
                "blocked": outcome.get("blocked", False),
                "reason": outcome["reason"],
                "exit_code": outcome["exit_code"],
                "duration_ms": outcome["duration_ms"],
                "transcript": outcome.get("transcript"),
            }
        )
        if outcome["ok"]:
            outcome["attempts"] = attempts
            return outcome
        last = outcome
        # Do not stop at a spent cap: a later entry may be local and uncapped, and
        # a capped provider refuses in milliseconds without spawning anything.

    if last is not None:
        for key in (
            "stdout",
            "stderr",
            "transcript",
            "truncated",
            "requires_verification",
            "prompt_sha256",
        ):
            report[key] = last[key]
    if attempts:
        report["reason"] = "no provider completed: " + "; ".join(
            f"{entry['provider']} {entry.get('reason') or entry.get('skipped') or 'failed'}"
            for entry in attempts
        )
    else:
        report["reason"] = "no provider is installed; run offload --install-missing"
    return report


def sensitive_values(
    cfg: dict[str, Any], prompt: str = "", env: dict[str, str] | None = None
) -> list[str]:
    """The values no offload artifact may contain: prompt, secrets and key env vars.

    The watch log imports this list rather than keeping a second, drifting copy.
    """
    sensitive = [prompt, *read_secrets(cfg).values()]
    source_env = env if env is not None else os.environ
    sensitive.extend(
        value
        for key, value in source_env.items()
        if re.search(r"(?:KEY|TOKEN|SECRET|PASSWORD|AUTH|CREDENTIAL)", key, re.IGNORECASE)
    )
    return [str(value) for value in sensitive if value]


def _log_result(
    cfg: dict[str, Any],
    result: dict[str, Any],
    prompt: str,
    log_dir: str | os.PathLike[str] | None,
    env: dict[str, str] | None = None,
) -> None:
    """Write the transcript. A failure to log is reported, never swallowed."""
    if not result.get("ok"):
        auth_result = dict(result)
        for key in ("stdout", "stderr"):
            auth_result[key] = str(auth_result.get(key) or "").replace(prompt, "[redacted]")
        sensitive = sensitive_values(cfg, prompt, env)
        auth_line = _auth_failure_line(auth_result, sensitive)
        if auth_line is not None:
            result["reason"] = f"needs sign-in: {auth_line}"
    store_prompt = bool(_offload_cfg(cfg).get("store_prompt", False))
    try:
        transcript = _write_transcript(
            _log_dir(cfg, log_dir),
            {
                **{key: value for key, value in result.items() if key != "transcript"},
                **({"attempt": _ATTEMPT.get()} if _ATTEMPT.get() > 1 else {}),
            },
            prompt,
            store_prompt=store_prompt,
        )
        result["transcript"] = str(transcript)
    except OSError as exc:
        result["log_error"] = str(exc)
    record_outcome(cfg, result, log_dir=log_dir)
    if result.get("ok") or result.get("usage"):
        quota_pools.record_cli_usage(
            cfg,
            str(result.get("provider") or ""),
            usage=result.get("usage") if isinstance(result.get("usage"), dict) else None,
            ok=bool(result.get("ok")),
            log_dir=_log_dir(cfg, log_dir),
        )


def _absorb_usage_file(result: dict[str, Any], usage_file: Path | None) -> None:
    if usage_file is None:
        return
    try:
        parsed = quota_pools.extract_copilot_usage(usage_file)
        if parsed is not None:
            result["usage"] = parsed
    finally:
        with contextlib.suppress(OSError):
            usage_file.unlink()


def _complete_batch(
    result: dict[str, Any],
    provider: Provider,
    stdout: str,
    stderr: str,
    *,
    exit_code: int | None,
    duration_ms: int,
    limit: float,
    timed_out: bool,
    cancelled: bool,
    brief_body: str = "",
) -> dict[str, Any]:
    """Turn one batch run's raw streams into the runner's report.

    Both the communicating path and the streaming path end here, so a provider
    that cannot stream cannot silently get a different notion of success.
    """
    raw_stdout = stdout or ""
    if provider.json_stdout == "opencode" and raw_stdout.strip():
        clean_out, parsed_usage = quota_pools.extract_opencode_json(raw_stdout)
        stdout = clean_out
        if parsed_usage is not None:
            result["usage"] = parsed_usage
    out, out_cut = _truncate(stdout or "", STDOUT_HEAD, keep="head")
    err, err_cut = _truncate(stderr or "", STDERR_TAIL, keep="tail")
    ok = (not timed_out) and (not cancelled) and exit_code == 0
    if cancelled:
        reason = "cancelled: another agent answered first (read-only run)"
    elif timed_out:
        reason = f"timeout after {limit:.0f}s; process group killed"
    elif exit_code != 0:
        # Its own last error line only: a reply, or a line in the middle of a log, proves nothing.
        said = (stderr or "").split("\nAvailable models", 1)[0].strip().rsplit("\n", 1)[-1]
        gone = _MODEL_GONE.match(said)
        reason = (
            f"{provider.name}: the model {gone['a'] or gone['b']} is no longer offered; choose another in config"
            if gone
            else f"{provider.name} exited {exit_code}"
        )
        empty = helper_state.out_of_quota_line(
            {"exit_code": exit_code, "stderr": stderr, "stdout": stdout}
        )
        if empty:
            reason = f"{provider.name} is out of quota: {empty}"
            result["out_of_quota"] = True
    elif not out.strip():
        ok = False
        reason = f"{provider.name} exited 0 but printed nothing"
    else:
        reason = "completed; output is unverified"

    blocker = find_blocker(out, ignore=brief_body) or find_blocker(err, ignore=brief_body)
    if blocker:
        ok = False
        reason = f"blocked: {blocker}"

    result.update(
        {
            "ok": ok,
            "ran": True,
            "reason": reason,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "duration_ms": duration_ms,
            "stdout": out,
            "stderr": err,
            "truncated": out_cut or err_cut,
            "blocked": bool(blocker),
            "blocker": blocker,
            "cancelled": cancelled,
        }
    )
    return result


def _pump_fd(
    fd: int,
    raw: list[bytes],
    on_text: Callable[[str], None] | None,
) -> None:
    """Read one pipe as it fills and hand stdout text over as it arrives."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    while True:
        try:
            chunk = os.read(fd, 65_536)
        except OSError:
            break
        if not chunk:
            break
        raw.append(chunk)
        if on_text is not None:
            text = decoder.decode(chunk)
            if text:
                try:
                    on_text(text)
                except Exception:  # noqa: BLE001 - a view must not kill a provider run
                    on_text = None
    if on_text is not None:
        tail = decoder.decode(b"", final=True)
        if tail:
            with contextlib.suppress(Exception):
                on_text(tail)


def _giving_up(
    patterns: Sequence[str], hopeless: threading.Event, pass_on: Callable[[str], None] | None
) -> Callable[[str], None]:
    """Watch stderr, line by line, for the words that mean waiting is pointless."""
    wanted = [re.compile(pattern) for pattern in patterns]
    held = [""]

    def seen(text: str) -> None:
        lines = (held[0] + text).split("\n")
        held[0] = lines.pop()[-8_000:]
        if any(pattern.search(line) for line in lines for pattern in wanted):
            hopeless.set()
        if pass_on is not None:
            with contextlib.suppress(Exception):
                pass_on(text)

    return seen


def _run_batch_streaming(
    provider: Provider,
    argv: list[str],
    workdir: Path,
    child_env: dict[str, str],
    limit: float,
    on_delta: Callable[[str], None] | None,
    cancel: threading.Event | None = None,
    brief_body: str = "",
    on_stderr: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run a batch provider and echo stdout as it is produced.

    The final report is built by `_complete_batch` from the same bytes the view
    saw, so streaming cannot change success, truncation or blocker detection.
    """
    result: dict[str, Any] = {}
    started = time.perf_counter()
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(workdir),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        result.update(
            {
                "ok": False,
                "reason": f"could not start {provider.binary}: {exc}",
                "ran": False,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        )
        return result

    assert process.stdout is not None and process.stderr is not None
    stdout_raw: list[bytes] = []
    stderr_raw: list[bytes] = []
    hopeless = threading.Event()
    if provider.give_up_on:
        on_stderr = _giving_up(provider.give_up_on, hopeless, on_stderr)
    readers = [
        threading.Thread(
            target=_pump_fd,
            args=(process.stdout.fileno(), stdout_raw, on_delta),
            daemon=True,
            name="offload-stdout",
        ),
        threading.Thread(
            target=_pump_fd,
            args=(process.stderr.fileno(), stderr_raw, on_stderr),
            daemon=True,
            name="offload-stderr",
        ),
    ]
    for reader in readers:
        reader.start()

    timed_out = False
    cancelled = False
    deadline = started + limit
    try:
        while True:
            if cancel is not None and cancel.is_set():
                cancelled = True
                _kill(process)
                break
            if process.poll() is not None:
                break
            if hopeless.is_set():
                _kill(process)
                break
            if time.perf_counter() >= deadline:
                timed_out = True
                _kill(process)
                break
            time.sleep(0.05)
    except BaseException:  # we are being stopped: a helper must not go on writing with nobody to report it
        _kill(process)
        raise
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)
    for reader in readers:
        reader.join(timeout=2)
    for stream in (process.stdout, process.stderr):
        with contextlib.suppress(OSError):
            stream.close()

    stdout = b"".join(stdout_raw).decode("utf-8", "replace")
    stderr = b"".join(stderr_raw).decode("utf-8", "replace")
    duration_ms = int((time.perf_counter() - started) * 1000)
    result.update(
        {
            "streamed": bool(stdout),
            "streaming": True,
            "stream_error": False,
        }
    )
    return _complete_batch(
        result,
        provider,
        stdout,
        stderr,
        exit_code=process.returncode,
        duration_ms=duration_ms,
        limit=limit,
        timed_out=timed_out,
        cancelled=cancelled,
        brief_body=brief_body,
    )


LOCAL_FAMILY = "local"


def _local_provider(cfg: dict[str, Any], name: str) -> Provider | None:
    """The provider when it runs on this machine's GPU (`family: local` or `local_gpu: true`)."""
    try:
        provider = providers(cfg).get(name)
    except OffloadError:
        return None
    if provider is None:
        return None
    if str(provider.family or "").lower() != LOCAL_FAMILY and not provider.local_gpu:
        return None
    return provider


def run(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    *,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
    cancel: threading.Event | None = None,
    on_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run one offload. Never raises for a failed provider; returns a report.

    A local-family provider (an Ollama model on this card) runs under the GPU
    lease: it is refused while an interactive session or another job holds it,
    and its wall time is recorded against the GPU budget.
    """
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "timeout_s": timeout_s,
        "dry_run": dry_run,
        "log_dir": log_dir,
        "env": env,
        "now": now,
        "cancel": cancel,
        "on_delta": on_delta,
    }
    barred = providers(cfg).get(name)
    if barred is not None and barred.blocked_reason:
        refused = _empty_result(name)
        refused["reason"] = f"blocked: {barred.blocked_reason}"
        return refused
    local = None if dry_run or not enabled(cfg) else _local_provider(cfg, name)
    if local is None:
        return _run_watching_files(cfg, name, prompt, kwargs, barred)
    from . import gpu as gpu_mod

    limit = max(1.0, float(timeout_s or local.timeout_s))
    try:
        with gpu_mod.local_model_lease(cfg, f"offload:{name}", ttl_s=limit + 120.0):
            return _run_one(cfg, name, prompt, **kwargs)
    except gpu_mod.GpuRefused as exc:
        refused = _empty_result(name)
        refused["reason"] = f"gpu lease: {exc}"
        refused["blocked"] = True
        return refused


def _run_watching_files(
    cfg: dict[str, Any], name: str, prompt: str, kwargs: dict[str, Any], provider: Any
) -> dict[str, Any]:
    """A run that, when a helper that may write fails, names the files it left changed."""
    before = None
    if provider is not None and not provider.read_only and not kwargs.get("dry_run") and enabled(cfg):
        with contextlib.suppress(OffloadError):
            before = helper_state.Tree(resolve_cwd(cfg, kwargs.get("cwd")))
    result = _run_one_retrying(cfg, name, prompt, **kwargs)
    if before is not None and result.get("ran") and not result.get("ok"):
        left = before.changed()
        if left is not None:
            result["left_changed"] = left
            if left:
                result["reason"] = f"{result.get('reason') or 'failed'}. {helper_state.left_words(left)}"
    return result


def _is_transient(result: dict[str, Any]) -> bool:
    if result.get("ok") or result.get("timed_out") or result.get("cancelled"):
        return False
    if result.get("exit_code") in (None, 0):
        return False
    tail = str(result.get("stderr") or "")[-4000:]
    return bool(TRANSIENT_RE.search(tail))


def _prompt_limit(cfg: dict[str, Any], name: str) -> int | None:
    try:
        provider = providers(cfg).get(name.strip().lower()) or providers(cfg).get(name)
    except OffloadError:
        return None
    return provider.max_prompt_chars if provider is not None else None


def _watch_data_dir(log_dir: str | os.PathLike[str] | None) -> Path | None:
    return Path(log_dir).parent if log_dir else None


def _start_watch(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    log_dir: str | os.PathLike[str] | None,
    env: dict[str, str] | None,
) -> watchlog.WatchLog | None:
    """Start a view of this run, never a condition of the run itself."""
    if watchlog.mode(cfg) == "off":
        return None
    try:
        watcher = watchlog.create(
            cfg,
            name,
            prompt,
            data_dir=_watch_data_dir(log_dir),
            prompt=prompt,
            env=env,
        )
        watcher.note("piped CLI output may be block-buffered; times are arrival times")
        watchlog.open_window(watcher, cfg)
        return watcher
    except Exception:  # noqa: BLE001 - a view must not fail a helper
        return None


def _finish_watch(
    watcher: watchlog.WatchLog | None, result: dict[str, Any], final: bool = True
) -> None:
    if watcher is None or not final:
        return
    with contextlib.suppress(Exception):
        watcher.finish(result)


def _watch_sink(watcher: watchlog.WatchLog | None, *, stream: str = "stdout"):
    if watcher is None:
        return None

    def deliver(text: str) -> None:
        with contextlib.suppress(Exception):
            watcher.append(text, stream=stream)

    return deliver


def _run_one_retrying(
    cfg: dict[str, Any], name: str, prompt: str, **kwargs: Any
) -> dict[str, Any]:
    """`_run_one`, retried on a transient network failure with a note about partial work."""
    holder: list[watchlog.WatchLog] = []
    watcher: watchlog.WatchLog | None = None
    result: dict[str, Any] = {}
    try:
        result = _run_one(
            cfg, name, prompt, **kwargs, _watcher=None, _watch_holder=holder, _final=False
        )
        watcher = holder[0] if holder else None
        retries = 0
        for pause in TRANSIENT_BACKOFF_S:
            cancel = kwargs.get("cancel")
            if kwargs.get("dry_run") or not _is_transient(result) or (cancel is not None and cancel.is_set()):
                break
            limit = _prompt_limit(cfg, name)
            if limit is not None and len(prompt) + len(TRANSIENT_NOTE) > limit:
                break  # the note would turn a network blip into a prompt-too-long refusal
            time.sleep(pause)
            retries += 1
            if watcher is not None:
                with contextlib.suppress(Exception):
                    watcher.retry(retries + 1)
            token = _ATTEMPT.set(retries + 1)
            try:
                result = _run_one(
                    cfg,
                    name,
                    prompt + TRANSIENT_NOTE,
                    **kwargs,
                    _watcher=watcher,
                    _final=False,
                )
            finally:
                _ATTEMPT.reset(token)
        if retries:
            result["retries"] = retries
        return result
    finally:
        _finish_watch(watcher, result)


def _empty_result(name: str) -> dict[str, Any]:
    return {
        "ok": False,
        "provider": name,
        "ran": False,
        "reason": "",
        "exit_code": None,
        "timed_out": False,
        "duration_ms": 0,
        "argv": [],
        "stdout": "",
        "stderr": "",
        "truncated": False,
        "transcript": None,
        "requires_verification": True,
        "verified": None,
        "prompt_sha256": "",
        "handoff": "",
        "brief": None,
        "brief_kept": False,
        "blocked": False,
        "blocker": None,
        "cancelled": False,
        "streamed": False,
        "streaming": False,
        "stream_error": False,
    }


_CONNECTOR_TARGETS: dict[str, tuple[str, str]] = {
    "claude": ("claude", ".mcp.json"),
    "copilot": ("copilot", ".mcp.json"),
    "copilot-review": ("copilot", ".mcp.json"),
    "opencode": ("opencode", "opencode.json"),
    "opencode-zen": ("opencode", "opencode.json"),
}


def _share_connectors(
    cfg: dict[str, Any], name: str, provider: Any, workdir: Path
) -> str | None:
    """Project the shared MCP servers into the helper's own worktree (opt-in).

    Writes only `<workdir>/.mcp.json` or `<workdir>/opencode.json`, never the
    owner's home. Returns a note on failure; a projection must not fail a run.
    """
    if not config_mod.get(cfg, "offload", "share_connectors", default=False):
        return None
    binary = Path(str(provider.command[0])).name.lower() if provider.command else ""
    entry = _CONNECTOR_TARGETS.get(name.strip().lower()) or _CONNECTOR_TARGETS.get(binary)
    if entry is None:
        return None
    from . import connect_export
    import yaml

    target_name, filename = entry
    try:
        servers = connect_export.shareable(cfg=cfg)
        connect_export.apply(
            connect_export.TARGETS[target_name], Path(workdir) / filename, servers
        )
    except (connect_export.ExportError, OSError, yaml.YAMLError) as exc:
        return f"connectors not shared: {exc}"
    return None


def _run_one(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    *,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
    cancel: threading.Event | None = None,
    on_delta: Callable[[str], None] | None = None,
    _watcher: watchlog.WatchLog | None = None,
    _watch_holder: list[watchlog.WatchLog] | None = None,
    _final: bool = True,
) -> dict[str, Any]:
    """One offload without the GPU lease; `run` adds it for local models.

    `cancel` is for a read-only loser in a fan-out: the wait is polled so another
    thread can stop it once a peer answers. It is ignored for a provider that
    could edit, because killing a half-written edit is worse than waiting.
    """
    watcher = _watcher
    lowered = name.strip().lower()
    if lowered in ("auto", "chain"):
        return run_chain(
            cfg,
            prompt,
            cwd=cwd,
            timeout_s=timeout_s,
            dry_run=dry_run,
            log_dir=log_dir,
            env=env,
            now=now,
        )
    if lowered in ("parallel", "fanout", "race", "gather"):
        return run_parallel(
            cfg,
            prompt,
            strategy=lowered if lowered in STRATEGIES else None,
            cwd=cwd,
            timeout_s=timeout_s,
            dry_run=dry_run,
            log_dir=log_dir,
            env=env,
            now=now,
        )
    result: dict[str, Any] = _empty_result(name)
    if not enabled(cfg):
        result["reason"] = "offload_disabled"
        return result

    try:
        provider = providers(cfg)[name]
        workdir = resolve_cwd(cfg, cwd)
        text = _validate_prompt(provider, prompt)
    except (OffloadError, KeyError) as exc:
        result["reason"] = str(exc)
        return result

    if provider.blocked_reason:
        result["reason"] = f"blocked: {provider.blocked_reason}"
        return result

    result["prompt_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    result["requires_verification"] = provider.produces_code
    result["handoff"] = provider.handoff

    if dry_run:
        try:
            result["argv"] = plan(cfg, name, text, cwd=str(workdir))
        except OffloadError as exc:
            result["reason"] = str(exc)
            return result
        result["ok"] = True
        result["reason"] = "dry_run: argv built, nothing executed"
        return result

    missing = missing_env(provider, read_secrets(cfg), env)
    if missing:
        # Cheap and decisive: a provider without its key cannot answer, and finding
        # that out by spawning it costs a slot and a timeout.
        result["reason"] = (
            f"missing_env: {', '.join(missing)} - add it to {secrets_path(cfg)}"
        )
        return result

    limit = max(1.0, float(timeout_s or provider.timeout_s))
    spend = usage(cfg, log_dir=log_dir, now=now)
    if (
        provider.counts_against_cap
        and spend["daily_cap"]
        and spend["runs"] >= spend["daily_cap"]
    ):
        result["reason"] = (
            f"daily_cap_reached: {spend['runs']} of {spend['daily_cap']} runs used today"
        )
        return result

    share_note = _share_connectors(cfg, name, provider, workdir)
    if share_note:
        result["connectors_note"] = share_note

    marker = (
        f"{provider.done_marker}_{uuid4().hex[:6]}"
        if provider.mode == "tty" and provider.done_marker
        else ""
    )
    # Written only when something will actually read it: a `{prompt}` command or a
    # paste-mode TUI must not leave a stray brief behind.
    wants_brief = (
        provider.mode == "tty" and provider.handoff == "brief"
    ) or any(
        token in part for part in provider.command for token in (BRIEF_TOKEN, INSTRUCTION_TOKEN)
    )
    brief_body = ""
    brief_path: Path | None = None
    if wants_brief:
        brief_body = brief_text(text, workdir=workdir, marker=marker)
        try:
            brief_path = write_brief(cfg, brief_body, workdir=workdir)
        except OSError as exc:
            result["reason"] = f"cannot write the brief: {exc}"
            return result
        result["brief_kept"] = _brief_keep(cfg)
        result["brief"] = str(brief_path) if _brief_keep(cfg) else None
    try:
        argv = plan(cfg, name, text, cwd=str(workdir), brief=brief_path)
    except OffloadError as exc:
        result["reason"] = str(exc)
        _discard_brief(cfg, brief_path)
        return result
    result["argv"] = [part.replace(text, PROMPT_TOKEN) for part in argv]
    usage_file: Path | None = None
    run_argv = list(argv)
    if provider.mode == "batch" and provider.usage_file_flag and not dry_run:
        fd, raw_usage_path = tempfile.mkstemp(prefix="faraday-usage-", suffix=".json")
        os.close(fd)
        usage_file = Path(raw_usage_path)
        run_argv.extend([provider.usage_file_flag, str(usage_file)])
    if watcher is None:
        watcher = _start_watch(cfg, name, text, log_dir, env)
        if watcher is not None and _watch_holder is not None:
            _watch_holder.append(watcher)
    watch_path = str(watcher.path) if watcher is not None else None
    watch_title = watcher.title if watcher is not None else ""

    try:
        with active_agents.tracking(
            lowered, watch_log=watch_path, title=watch_title
        ):
            if provider.mode == "tty":
                try:
                    outcome = _run_tty(
                        provider,
                        run_argv,
                        _tty_prompt(text, marker, brief_path),
                        workdir,
                        child_env(cfg, provider, env),
                        limit,
                        marker,
                        brief_body,
                        cancel=cancel,
                        on_clean=_watch_sink(watcher),
                    )
                except OffloadError as exc:
                    result["reason"] = str(exc)
                    _finish_watch(watcher, result, _final)
                    _discard_brief(cfg, brief_path)
                    return result
                result.update(outcome)
                _finish_watch(watcher, result, _final)
                _log_result(cfg, result, text, log_dir, env)
                _discard_brief(cfg, brief_path)
                return result

            if provider.mode == "batch" and (
                on_delta is not None or watcher is not None or provider.give_up_on
            ):
                watch_stdout = _watch_sink(watcher)

                def deliver_stdout(text: str) -> None:
                    if watch_stdout is not None:
                        watch_stdout(text)
                    if on_delta is not None:
                        with contextlib.suppress(Exception):
                            on_delta(text)

                outcome = _run_batch_streaming(
                    provider,
                    run_argv,
                    workdir,
                    child_env(cfg, provider, env),
                    limit,
                    deliver_stdout,
                    cancel=cancel,
                    brief_body=brief_body,
                    on_stderr=_watch_sink(watcher, stream="stderr"),
                )
                result.update(outcome)
                _absorb_usage_file(result, usage_file)
                usage_file = None
                # The streaming branch builds the same completion report; keep the
                # caller's verification contract and log the final bytes, not chunks.
                result["stdout"] = _truncate(
                    str(outcome.get("stdout") or ""), STDOUT_HEAD, keep="head"
                )[0]
                _finish_watch(watcher, result, _final)
                _log_result(cfg, result, text, log_dir, env)
                _discard_brief(cfg, brief_path)
                return result

            started = time.perf_counter()
            try:
                process = subprocess.Popen(
                    run_argv,
                    cwd=str(workdir),
                    env=child_env(cfg, provider, env),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=os.name != "nt",
                )
            except OSError as exc:
                result["reason"] = f"could not start {provider.binary}: {exc}"
                result["duration_ms"] = int((time.perf_counter() - started) * 1000)
                _finish_watch(watcher, result, _final)
                _discard_brief(cfg, brief_path)
                return result

            timed_out = False
            cancelled = False
            try:
                if cancel is None:
                    try:
                        stdout, stderr = process.communicate(timeout=limit)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        _kill(process)
                        stdout, stderr = process.communicate()
                else:
                    # Polled, not blocked: a read-only loser must be stoppable the moment a
                    # peer answers. The provider cannot have written anything, so the kill
                    # cannot leave a half-applied edit behind.
                    deadline = started + limit
                    while True:
                        if cancel.is_set():
                            cancelled = True
                            _kill(process)
                            stdout, stderr = process.communicate()
                            break
                        remaining = deadline - time.perf_counter()
                        if remaining <= 0:
                            timed_out = True
                            _kill(process)
                            stdout, stderr = process.communicate()
                            break
                        try:
                            stdout, stderr = process.communicate(timeout=min(0.25, remaining))
                            break
                        except subprocess.TimeoutExpired:
                            continue
            except BaseException:  # we are being stopped: a helper must not go on writing with nobody to report it
                _kill(process)
                raise
            duration_ms = int((time.perf_counter() - started) * 1000)
            result = _complete_batch(
                result,
                provider,
                stdout or "",
                stderr or "",
                exit_code=process.returncode,
                duration_ms=duration_ms,
                limit=limit,
                timed_out=timed_out,
                cancelled=cancelled,
                brief_body=brief_body,
            )
            _absorb_usage_file(result, usage_file)
            usage_file = None
            _finish_watch(watcher, result, _final)
            _log_result(cfg, result, text, log_dir, env)
            _discard_brief(cfg, brief_path)
            return result
    finally:
        if usage_file is not None:
            with contextlib.suppress(OSError):
                usage_file.unlink()


# --------------------------------------------------------------------------
# Parallel dispatch
# --------------------------------------------------------------------------
def _parallel_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _offload_cfg(cfg).get("parallel") or {}
    if not isinstance(node, dict):
        raise OffloadError("offload.parallel must be a mapping")
    return node


def parallel_enabled(cfg: dict[str, Any]) -> bool:
    """Off by default: fan-out spends several quotas for one question."""
    return bool(_parallel_cfg(cfg).get("enabled", False))


def parallel_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _parallel_cfg(cfg)
    strategy = str(node.get("strategy") or "race").strip().lower()
    if strategy not in STRATEGIES:
        raise OffloadError(
            f"offload.parallel.strategy must be one of {', '.join(STRATEGIES)}, got '{strategy}'"
        )
    try:
        width = int(node.get("max_parallel", 3))
        per_family = int(node.get("max_per_family", 1))
    except (TypeError, ValueError) as exc:
        raise OffloadError("offload.parallel.max_parallel must be an integer") from exc
    cancel_losers = str(node.get("cancel_losers") or "read_only").strip().lower()
    if cancel_losers not in CANCEL_MODES:
        raise OffloadError(
            f"offload.parallel.cancel_losers must be one of {', '.join(CANCEL_MODES)}"
        )
    return {
        "strategy": strategy,
        "max_parallel": max(1, width),
        "max_per_family": max(0, per_family),
        "cancel_losers": cancel_losers,
    }


def run_parallel(
    cfg: dict[str, Any],
    prompt: str,
    *,
    only: Sequence[str] | None = None,
    strategy: str | None = None,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Put one brief to several free agents at once, and report who answered.

    Each worker is a normal `run()`: same allowlisted environment, same argv-only
    invocation, same hard timeout, and a transcript per attempt. Fan-out changes
    the order of spending, not the trust model - every reply is still unverified.

    `strategy: race` reports the first completion and `gather` reports all of
    them; `gather` is only `ok` when every run completed, so a partial gather is
    visible instead of reading as success.
    """
    report: dict[str, Any] = {
        "ok": False,
        "provider": "parallel",
        "strategy": "",
        "ran": False,
        "reason": "",
        "duration_ms": 0,
        "requires_verification": True,
        "verified": None,
        "prompt_sha256": "",
        "winner": None,
        "agreement": "",
        "compared": [],
        "diff": "",
        "cancelled": [],
        "peers": [],
        "policy": {},
        "outcomes": [],
        "skipped": [],
        "not_run": [],
    }
    if not enabled(cfg):
        report["reason"] = "offload_disabled"
        return report
    if not parallel_enabled(cfg):
        report["reason"] = "offload.parallel.enabled is false; use provider: auto for the chain"
        return report
    try:
        settings = parallel_settings(cfg)
    except OffloadError as exc:
        report["reason"] = str(exc)
        return report
    chosen = (strategy or settings["strategy"]).strip().lower()
    if chosen not in STRATEGIES:
        report["reason"] = f"strategy must be one of {', '.join(STRATEGIES)}, got '{chosen}'"
        return report
    report["strategy"] = chosen
    if not (prompt or "").strip():
        report["reason"] = "an offload needs a prompt"
        return report
    try:
        names = resolve_chain(cfg, only)
        resolve_cwd(cfg, cwd)
        known = providers(cfg)
    except OffloadError as exc:
        report["reason"] = str(exc)
        return report

    ordered, notes = apply_policy(cfg, names, log_dir=log_dir, now=now)
    report["policy"] = notes
    available: list[str] = []
    for name in ordered:
        if notes.get(name, "").startswith("needs sign-in"):
            report["skipped"].append({"provider": name, "reason": notes[name]})
            continue
        if shutil.which(known[name].binary) is None:
            report["skipped"].append({"provider": name, "reason": "not installed"})
            continue
        available.append(name)
    if not available:
        report["reason"] = "no provider is installed; run offload --install-missing"
        return report

    # A provider that just asked for a cooldown is not spawned: re-asking spends a
    # slot and a timeout to relearn the same 429. If that leaves nothing, the
    # cooldown is ignored rather than making a fan-out impossible.
    cooled = [name for name in available if notes.get(name, "").startswith("cooldown")]
    candidates = [name for name in available if name not in cooled]
    if candidates:
        for name in cooled:
            report["skipped"].append({"provider": name, "reason": notes[name]})
    else:
        candidates = available

    queued: list[str] = []
    families: Counter[str] = Counter()
    for name in candidates:
        family = known[name].family or name
        if settings["max_per_family"] and families[family] >= settings["max_per_family"]:
            report["skipped"].append(
                {"provider": name, "reason": f"family '{family}' already in this fan-out"}
            )
            continue
        if len(queued) >= settings["max_parallel"]:
            report["not_run"].append(name)
            continue
        queued.append(name)
        families[family] += 1
    report["peers"] = list(queued)
    if not queued:
        report["reason"] = "no provider is eligible for a fan-out"
        return report
    if dry_run:
        for name in queued:
            report["outcomes"].append(
                run(
                    cfg,
                    name,
                    prompt,
                    cwd=cwd,
                    timeout_s=timeout_s,
                    dry_run=True,
                    log_dir=log_dir,
                    env=env,
                    now=now,
                )
            )
        report["ok"] = all(entry["ok"] for entry in report["outcomes"])
        report["reason"] = "dry_run: argv built for each provider, nothing executed"
        return report

    # The cap is a spend limit, so slots are reserved once, up front: N workers
    # cannot each read the same pre-run count and all decide they fit.
    spend = usage(cfg, log_dir=log_dir, now=now)
    cap = spend["daily_cap"]
    if cap:
        uncapped = _uncapped_names(cfg)
        remaining = max(0, cap - spend["runs"])
        paid = [name for name in queued if name not in uncapped]
        free = [name for name in queued if name in uncapped]
        if remaining < len(paid):
            report["not_run"] = paid[remaining:] + report["not_run"]
            paid = paid[:remaining]
        keep = set(paid) | set(free)
        queued = [name for name in queued if name in keep]
        if not queued:
            report["reason"] = f"daily_cap_reached: {spend['runs']} of {cap} runs used today"
            return report

    started = time.perf_counter()
    events = {name: threading.Event() for name in queued}
    with ThreadPoolExecutor(max_workers=len(queued)) as pool:
        futures = {
            pool.submit(
                run,
                cfg,
                name,
                prompt,
                cwd=cwd,
                timeout_s=timeout_s,
                log_dir=log_dir,
                env=env,
                now=now,
                cancel=events[name],
            ): name
            for name in queued
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                outcome = future.result()
                report["outcomes"].append(outcome)
                if (
                    outcome.get("ok")
                    and chosen == "race"
                    and settings["cancel_losers"] == "read_only"
                ):
                    # Only a peer that cannot write may be stopped: its process is
                    # read-only by construction, so no half-applied edit is lost.
                    for peer in queued:
                        if peer != name and known[peer].read_only:
                            events[peer].set()
            except (OffloadError, OSError, subprocess.SubprocessError, ValueError) as exc:
                # A provider that breaks its own run must not lose the others, but
                # anything outside these is a bug here and should surface.
                report["outcomes"].append(
                    {
                        "ok": False,
                        "provider": name,
                        "ran": False,
                        "reason": f"runner error: {exc}",
                        "stdout": "",
                        "stderr": "",
                        "duration_ms": 0,
                    }
                )
    report["duration_ms"] = int((time.perf_counter() - started) * 1000)
    report["ran"] = any(entry.get("ran") for entry in report["outcomes"])

    winners = [entry for entry in report["outcomes"] if entry.get("ok")]
    report["winner"] = winners[0]["provider"] if winners else None
    report["cancelled"] = [
        str(entry.get("provider")) for entry in report["outcomes"] if entry.get("cancelled")
    ]
    if report["outcomes"]:
        report["prompt_sha256"] = str(report["outcomes"][0].get("prompt_sha256") or "")
    if chosen == "gather":
        comparison = compare_replies(report["outcomes"])
        report["agreement"] = comparison["agreement"]
        report["compared"] = comparison["providers"]
        report["diff"] = comparison["diff"]
        # Divergent replies name no winner: choosing one would be a verdict this
        # runner is not entitled to make.
        report["winner"] = comparison["winner"] if winners else None
    else:
        report["agreement"] = "single" if winners else "none"
    if not winners:
        report["reason"] = "no provider completed: " + "; ".join(
            f"{entry.get('provider')} {entry.get('reason') or 'failed'}"
            for entry in report["outcomes"]
        )
        return report
    report["ok"] = len(winners) == len(report["outcomes"]) if chosen == "gather" else True
    detail = f"{len(winners)} of {len(report['outcomes'])} completed; output is unverified"
    if chosen == "gather" and report["ok"] and report.get("agreement"):
        detail += f"; replies {report['agreement']}"
    if report["cancelled"]:
        detail += "; cancelled after a winner: " + ", ".join(report["cancelled"])
    if chosen == "gather" and not report["ok"]:
        detail = "gather was partial: " + "; ".join(
            f"{entry.get('provider')} {entry.get('reason') or 'failed'}"
            for entry in report["outcomes"]
            if not entry.get("ok")
        )
    if report["not_run"]:
        detail += (
            "; not launched (max_parallel or daily cap): "
            + ", ".join(report["not_run"])
        )
    report["reason"] = detail
    return report
