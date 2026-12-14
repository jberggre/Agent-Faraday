"""Inbound Telegram: one owner message, one scoped agent turn, one reply.

This is the inbound half of the Hermes replacement, and it is deliberately
narrower than a chat app:

* nothing is answered for a sender that is not on the allowlist, and an empty
  allowlist refuses everyone instead of inviting everyone — fail closed, the same
  rule the daemon's command poller applies;
* an `update_id` is answered once. Telegram redelivers after a timeout, and a
  chat that answers twice is worse than one that answers late;
* a request that needs a person is written to `needs_owner.jsonl` before the
  reply is sent, so the decision survives a restart and shows up in
  `faraday needs-owner`. It is never dropped because a model failed.

The agent call is `runner.run_agent` on the dispatcher's own `route_request`
task, so the roster contract, the scoped brief and the verifier gate apply here
exactly as they do on the console. Outbound goes through
`notify.TelegramNotifier`; this module fetches updates over HTTP and nothing
else. A `/command` that the daemon already understands is spooled to
`commands.jsonl` rather than answered, so one poller serves both chat and
control: the daemon drains the spool on its next tick.

Never run this and `daemons/telegram_control.py` against the same bot. Two
`getUpdates` consumers split one update stream, which is why the cutover is a
single owner decision (`docs/HERMES-RETIREMENT.md`).
"""
from __future__ import annotations

import contextlib
import functools
import importlib.util
import json
import mimetypes
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

try:  # pragma: no cover - every target host has fcntl
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from . import config as config_mod
from . import context_glue
from . import fsutil
from . import gateway_build
from . import gateway_routing
from . import needs_owner
from . import runner as runner_mod
from .notify import (
    MAX_SEND_ATTEMPTS,
    RETRYABLE_STATUS,
    TELEGRAM_TOKEN_ENV,
    NotifyError,
    TelegramNotifier,
    retry_after,
)
from .safety.outbound_guard import OutboundBlockedError, enforce_outbound_guard

OWNER_IDS_ENV = "FARADAY_TELEGRAM_OWNER_IDS"
OWNER_ID_ENV = "FARADAY_TELEGRAM_OWNER_ID"
AGENT = "dispatcher"
TASK = "route_request"
STATE_NAME = "telegram_gateway_state.json"
LOCK_NAME = "telegram_gateway.lock"
SESSION_PREFIX = "tg-"
SEEN_LIMIT = 500
HISTORY_MESSAGES = 20
FACTS_CHARS = 1200
PROMPT_HISTORY_CHARS = 4000
MAX_STORED_MESSAGES = 40
MAX_REPLY_CHARS = 3900  # Telegram's hard limit is 4096; leave room for the marker
MAX_CAPTION_CHARS = 1024
MAX_PHOTO_BYTES = 10_485_760
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
MAX_RETRY_AFTER_S = 60
RETRY_BASE_S = 2.0
RETRY_MAX_S = 30.0
QUEUED_REPLY = "That needs a person, so I put it in the owner queue."
FAILED_REPLY = "I could not answer that, so I put it in the owner queue."
UNSUPPORTED_REPLY = "I can only read text messages right now."
COMMAND_REPLY = "Queued for the daemon."
RESTARTED_REPLY = (
    "I restarted before I could answer that. Nothing was lost on your side; "
    "please send it again if you still need it."
)

# A message that asks for one of these is a decision, not a question. The list is
# intentionally conservative: a false queue costs one tap, a false action is the
# failure the roster exists to prevent. Read-only phrasing ("order status")
# matches nothing here.
OWNER_ONLY_PATTERNS = (
    ("send", r"\b(?:send|post|publish|upload)\b"),
    ("money", r"\b(?:refund|charge|invoice|purchase|buy|pay)\b"),
    ("delete", r"\b(?:delete|erase|wipe)\b"),
    ("ship", r"\b(?:push|merge|deploy|release)\b"),
    ("sudo", r"\bsudo\b"),
    ("price", r"\bprice\s+(?:change|update|increase|drop)\b"),
)
# A message that asks for investigation of the code or the system is work, not a
# question: one model call with no tools cannot do it and, measured 2026-11-26,
# answered "the architect's review is in progress" with nothing running. These
# start a real read-only run instead. Conservative: a miss falls back to chat.
WORK_PATTERN = re.compile(
    r"\b(?:review|audit|investigat|analy[sz]|inspect|diagnos|look(?:ing)?\s+(?:into|at)|"
    r"go\s+through|dig\s+into|find\s+out\s+why)\w*.*\b(?:code|codebase|repo|repository|source|tests?|"
    r"ci|bug|failure|failing|error|module|file|workbench|gateway|console|daemon)\b",
    re.IGNORECASE | re.DOTALL,
)
STARTED_REPLY = (
    "Started a read-only run on the repository (it can read files and run searches, "
    "not change anything). I'll send the result here when it finishes."
)
BUSY_REPLY = "A run is still working on your earlier request; I'll send its result first."
WORK_TIMEOUT_S = 1800.0
_ACTIVE_WORK: set[int] = set()
_WORK_LOCK = threading.Lock()
REFUSAL_PREFIXES = ("refuse:", "refused:", "faraday: refuse", "faraday: refused")


class Updates(Protocol):
    def get_updates(
        self, offset: int, *, limit: int = 20, timeout_s: int = 0
    ) -> list[dict[str, Any]]: ...


class TelegramUpdates:
    """The one Telegram call this module makes: fetch updates."""

    api = "https://api.telegram.org/bot{token}/getUpdates"

    def __init__(self, token: str, *, timeout: float = 35.0) -> None:
        if not token:
            raise ValueError("a bot token is required to poll updates")
        self._token = token
        self.timeout = timeout

    def get_updates(
        self, offset: int, *, limit: int = 20, timeout_s: int = 0
    ) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {
                "offset": offset,
                "limit": limit,
                "timeout": timeout_s,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            }
        )
        url = f"{self.api.format(token=self._token)}?{query}"
        payload: Any = None
        for attempt in range(5):
            try:
                with urllib.request.urlopen(url, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                # Flood control is a wait, not a crash: Telegram says how long.
                # A loop, not recursion, so a long 429 storm cannot exhaust the
                # stack before `serve` gets to back off in its own loop.
                if exc.code == 429 and attempt < 4:
                    time.sleep(retry_after(exc, cap=MAX_RETRY_AFTER_S))
                    continue
                raise RuntimeError(f"getUpdates failed: HTTP {exc.code}") from exc
            except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"getUpdates failed: {exc}") from exc
        if isinstance(payload, dict) and payload.get("ok") is False:
            raise RuntimeError(f"getUpdates refused: {payload.get('description', 'unknown')}")
        result = payload.get("result") if isinstance(payload, dict) else None
        return list(result or [])


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def _int_set(text: str) -> set[int]:
    values: set[int] = set()
    for chunk in str(text or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            values.add(int(chunk))
    return values


def owner_ids(
    cfg: dict[str, Any], environ: dict[str, str] | None = None
) -> set[int]:
    """User ids from config, overridden by the environment.

    The env var is the plural form because it is a set; the singular daemon name
    is still read so an existing secrets file keeps working. A user id and never
    a chat id: a group chat id is shared and is not a secret.
    """
    env = environ if environ is not None else os.environ
    ids = _int_set(env.get(OWNER_IDS_ENV, "")) | _int_set(env.get(OWNER_ID_ENV, ""))
    configured = config_mod.get(cfg, "daemon", "telegram", "owner_ids", default=[]) or []
    if isinstance(configured, (list, tuple)):
        for value in configured:
            try:
                ids.add(int(value))
            except (TypeError, ValueError):
                continue
    return ids


@functools.lru_cache(maxsize=1)
def commit() -> str:
    """The commit this process was started from. Cached: the code cannot change."""
    try:
        result = subprocess.run(
            ["git", "-C", str(config_mod.REPO_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            check=False,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def token(environ: dict[str, str] | None = None) -> str:
    env = environ if environ is not None else os.environ
    return env.get(TELEGRAM_TOKEN_ENV, "")


def service_environ(cfg: dict[str, Any], base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment the unit has: the process environment plus the secrets file.

    `deploy/systemd/faraday-telegram-control.service` loads
    `~/.config/faraday/secrets.env` through `EnvironmentFile=`, but a shell
    running `faraday telegram status` has none of it. Reading the same file here
    keeps the preflight honest: it reports what `serve` will actually resolve. A
    variable already in the process environment still wins, exactly as
    `Environment=` wins over `EnvironmentFile=` in the unit.
    """
    env = dict(os.environ if base is None else base)
    from . import offload as offload_mod  # local: the gateway must import without it

    for key, value in offload_mod.read_secrets(cfg).items():
        env.setdefault(key, value)
    return env


# ---------------------------------------------------------------------------
# State and sessions
# ---------------------------------------------------------------------------
def state_path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / STATE_NAME


def lock_path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / LOCK_NAME


def acquire_lock(path: Path) -> tuple[bool, Any]:
    """One consumer per bot, enforced instead of documented.

    Returns ``(locked, handle)``. The daemon takes the same lock pattern on
    ``daemon.lock``; here the invariant is sharper, because two `getUpdates`
    consumers split one update stream and neither notices the loss.
    """
    if fcntl is None:  # pragma: no cover - no flock on this platform
        return True, None
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False, None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return True, handle


def release_lock(handle: Any) -> None:
    if handle is None:
        return
    with contextlib.suppress(OSError):
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    with contextlib.suppress(OSError):
        handle.close()


def _empty_state() -> dict[str, Any]:
    return {
        "offset": 0,
        "seen": [],
        "last_update_id": None,
        "accepted": 0,
        "rejected": 0,
        "duplicates": 0,
        "last_poll_at": None,
    }


def load_state(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty_state()
    if not isinstance(parsed, dict):
        return _empty_state()
    state = _empty_state()
    state.update(parsed)
    return state


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    fsutil.atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True))


def save_state(path: Path, state: dict[str, Any]) -> None:
    _write_json(path, state)


def sessions_dir(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "sessions"


def session_path(cfg: dict[str, Any], chat_id: int) -> Path:
    return sessions_dir(cfg) / f"{SESSION_PREFIX}{chat_id}.json"


def load_session(cfg: dict[str, Any], chat_id: int) -> dict[str, Any]:
    path = session_path(cfg, chat_id)
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        parsed = None
    if not isinstance(parsed, dict):
        return {
            "chat_id": chat_id,
            "agent": AGENT,
            "task": TASK,
            "created_at": None,
            "updated_at": None,
            "messages": [],
        }
    parsed.setdefault("chat_id", chat_id)
    parsed.setdefault("agent", AGENT)
    parsed.setdefault("task", TASK)
    if not isinstance(parsed.get("messages"), list):
        parsed["messages"] = []
    return parsed


def save_session(cfg: dict[str, Any], session: dict[str, Any]) -> None:
    messages = session.get("messages") or []
    session["messages"] = messages[-MAX_STORED_MESSAGES:]
    _write_json(session_path(cfg, int(session["chat_id"])), session)


def session_count(cfg: dict[str, Any]) -> int:
    root = sessions_dir(cfg)
    if not root.is_dir():
        return 0
    return sum(1 for path in root.glob(f"{SESSION_PREFIX}*.json") if path.is_file())


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def requires_owner(text: str) -> str:
    """Return the rule that makes this message a human decision, or ``""``."""
    lowered = str(text or "").lower()
    for label, pattern in OWNER_ONLY_PATTERNS:
        if re.search(pattern, lowered):
            return label
    return ""


def looks_like_refusal(text: str) -> bool:
    lowered = str(text or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in REFUSAL_PREFIXES)


def _command(text: str) -> tuple[str, str] | None:
    """A slash command the daemon already understands, or ``None``."""
    raw = str(text or "").strip()
    if not raw.startswith("/"):
        return None
    try:
        from daemons.telegram_control import COMMANDS, parse_command
    except ImportError:  # pragma: no cover - the daemon package always ships here
        return None
    command, argument = parse_command(raw)
    return (command, argument) if command in COMMANDS else None


def _spool_command(cfg: dict[str, Any], update: dict[str, Any], command: tuple[str, str]) -> None:
    from daemons.telegram_control import append_command, commands_path

    message = update.get("message") or {}
    append_command(
        commands_path(cfg),
        {
            "at": datetime.now(UTC).isoformat(),
            "command": command[0],
            "argument": command[1],
            "user_id": (message.get("from") or {}).get("id"),
            "chat_id": (message.get("chat") or {}).get("id"),
            "update_id": int(update.get("update_id") or 0),
        },
    )


# ---------------------------------------------------------------------------
# The turn
# ---------------------------------------------------------------------------
def build_inline_keyboard(item_id: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "Allow", "callback_data": f"allow:{item_id}"},
                {"text": "Not now", "callback_data": f"deny:{item_id}"},
            ]
        ]
    }


def _http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="ignore")
        body = json.loads(raw) if raw else {}
        if isinstance(body, dict) and body.get("description"):
            return f"HTTP {exc.code}: {body['description']}"
    except (OSError, ValueError, TypeError):
        pass
    return f"HTTP {exc.code}"


def _api(
    method: str,
    payload: dict[str, Any],
    *,
    environ: dict[str, str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if method == "sendMessage" and payload.get("text"):
        enforce_outbound_guard(str(payload["text"]), channel="telegram", cfg=cfg)
    bot_token = token(environ if environ is not None else service_environ(cfg or config_mod.load()))
    if not bot_token:
        raise NotifyError(f"{TELEGRAM_TOKEN_ENV} is not set")
    encoded = urllib.parse.urlencode(
        {
            key: json.dumps(value, separators=(",", ":")) if isinstance(value, (dict, list)) else str(value)
            for key, value in payload.items()
        }
    ).encode("utf-8")
    body: Any = None
    for attempt in range(MAX_SEND_ATTEMPTS):
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/{method}",
            data=encoded,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10.0) as response:
                body = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_STATUS and attempt + 1 < MAX_SEND_ATTEMPTS:
                time.sleep(retry_after(exc))
                continue
            raise NotifyError(f"telegram {method} failed: {_http_error_detail(exc)}") from exc
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise NotifyError(f"telegram {method} failed: {type(exc).__name__}") from exc
    if not isinstance(body, dict) or not body.get("ok"):
        detail = body.get("description", body) if isinstance(body, dict) else "non-object response"
        raise NotifyError(f"telegram {method} rejected: {detail}")
    return body


def send_message(
    chat_id: int,
    text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    environ: dict[str, str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return _api("sendMessage", payload, environ=environ, cfg=cfg)


def send_photo(
    chat_id: int,
    photo_path: str | Path,
    *,
    caption: str = "",
    environ: dict[str, str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Upload one local image to Telegram via sendPhoto (multipart/form-data)."""
    target = Path(photo_path)
    if not target.is_file():
        raise NotifyError(f"telegram sendPhoto missing file: {target}")
    raw = target.read_bytes()
    if not raw:
        raise NotifyError(f"telegram sendPhoto empty file: {target.name}")
    if len(raw) > MAX_PHOTO_BYTES:
        raise NotifyError(f"telegram sendPhoto file exceeds 10 MiB limit: {target.name}")

    clean_caption = str(caption or "").strip()[:MAX_CAPTION_CHARS]
    if clean_caption:
        enforce_outbound_guard(clean_caption, channel="telegram", cfg=cfg)

    bot_token = token(environ if environ is not None else service_environ(cfg or config_mod.load()))
    if not bot_token:
        raise NotifyError(f"{TELEGRAM_TOKEN_ENV} is not set")

    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", target.name) or "image.png"
    boundary = f"----FaradayBoundary{uuid.uuid4().hex}"
    mime = mimetypes.guess_type(safe_name)[0] or "image/png"
    parts: list[bytes] = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'.encode("utf-8"),
    ]
    if clean_caption:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{clean_caption}\r\n'.encode(
                "utf-8"
            )
        )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{safe_name}"\r\n'
        f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
        + raw
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body_bytes = b"".join(parts)

    body: Any = None
    for attempt in range(MAX_SEND_ATTEMPTS):
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/sendPhoto",
            data=body_bytes,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30.0) as response:
                body = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_STATUS and attempt + 1 < MAX_SEND_ATTEMPTS:
                time.sleep(retry_after(exc))
                continue
            raise NotifyError(f"telegram sendPhoto failed: {_http_error_detail(exc)}") from exc
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise NotifyError(f"telegram sendPhoto failed: {type(exc).__name__}") from exc
    if not isinstance(body, dict) or not body.get("ok"):
        detail = body.get("description", "rejected") if isinstance(body, dict) else "non-object response"
        raise NotifyError(f"telegram sendPhoto rejected: {detail}")
    return body


def live_facts(cfg: dict[str, Any]) -> str:
    """The read-only brief this turn may quote, or ``""`` when unavailable.

    `runner.run_agent` is one model call with no tool channel, so a dispatcher
    asked about the shop can only answer from what is in its prompt. Without
    this it did the plausible thing and claimed a `morning_digest` call it never
    made (measured 2026-11-25). The brief is the same one `ops_brief` gives the
    console; failures are an empty string, never an invented status.
    """
    if not bool(config_mod.get(cfg, "gateway", "facts", default=True)):
        return ""
    try:
        from . import plugin_api
        gw_extensions = plugin_api.active().gateway_extensions
        if not gw_extensions:
            return ""
        for ext in gw_extensions.values():
            if ext.brief_fn is not None:
                brief = ext.brief_fn(persona="nebula")
                if brief:
                    return str(brief.get("text") or "").strip()[:FACTS_CHARS]
    except Exception:  # noqa: BLE001 - missing facts must not block a reply
        return ""
    return ""


def build_prompt(session: dict[str, Any], text: str, *, facts: str = "") -> str:
    """The message, this chat's history and the measured facts, in one turn."""
    lines = [
        "Answer one Telegram message from the owner, in plain prose.",
        (
            "This channel gives you no tools in this turn: never claim to have called one, "
            "and never write the router's '→ agent:task' prefix. If the owner asks you to do "
            "work (review, investigate, fix), say plainly that nothing has been started; never "
            "say it is in progress or that you will report back."
        ),
        (
            "Use only the facts below. Do not add a severity, a cause or a number they do "
            "not contain, and do not describe a passing check as a fault."
        ),
        "Reply in two or three sentences; no headings.",
        "",
    ]
    if facts:
        lines.extend(["Read-only facts measured just now (the only source for numbers):", facts, ""])
    else:
        lines.extend(
            ["No live facts are available this turn; say so plainly if the answer needs them.", ""]
        )
    history = session.get("messages") or []
    if history:
        kept_lines: list[str] = []
        used = 0
        for item in reversed(history[-HISTORY_MESSAGES:]):
            speaker = "Owner" if item.get("role") == "user" else "You"
            line = f"{speaker}: {item.get('text', '')}"
            if used + len(line) > PROMPT_HISTORY_CHARS:
                break
            kept_lines.append(line)
            used += len(line)
        if kept_lines:
            lines.append("Earlier in this chat:")
            lines.extend(reversed(kept_lines))
            lines.append("")
    lines.append(f"Owner: {text}")
    return "\n".join(lines).strip() + "\n"


def ask_agent(cfg: dict[str, Any], prompt: str) -> dict[str, Any]:
    return runner_mod.run_agent(cfg, AGENT, TASK, prompt)


def is_work_request(text: str) -> bool:
    """Is this an ask to investigate the code or system, not a chat question?"""
    return bool(WORK_PATTERN.search(text or ""))


def run_work(
    cfg: dict[str, Any], text: str, *, model_factory: Any = None, **runtime_kwargs: Any
) -> dict[str, Any]:
    """One read-only agent run on the repository; returns {ok, text, reason}."""
    import io

    from . import headless

    workspace = str(config_mod.get(cfg, "gateway", "workspace", default="") or config_mod.REPO_ROOT)
    out = io.StringIO()
    code = headless.run_headless(
        cfg,
        text,
        workspace,
        agent=str(config_mod.get(cfg, "gateway", "work_agent", default="builder")),
        mode="plan",
        approve="readonly",
        fmt="json",
        timeout_s=WORK_TIMEOUT_S,
        out=out,
        model_factory=model_factory,
        **runtime_kwargs,
    )
    try:
        report = json.loads(out.getvalue().strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "text": "", "reason": f"run exited {code} without a report"}
    answer = str(report.get("text") or "").strip()
    return {
        "ok": code == 0 and bool(answer),
        "text": answer,
        "reason": str(report.get("reason") or report.get("status") or ""),
    }


def start_work(
    cfg: dict[str, Any],
    *,
    text: str,
    chat_id: int,
    send: Callable[[int, str], None],
    run: Callable[..., dict[str, Any]] | None = None,
    background: bool = True,
) -> bool:
    """Run `text` as read-only work and send the real result when it ends.

    Returns False when this chat already has a run going. The result, or the
    reason there is none, is what gets sent: never a promise the run cannot keep.
    """
    with _WORK_LOCK:
        if chat_id in _ACTIVE_WORK:
            return False
        _ACTIVE_WORK.add(chat_id)

    def job() -> None:
        try:
            try:
                report = (run or run_work)(cfg, text)
            except Exception as exc:  # noqa: BLE001 - the owner must hear a failure
                report = {"ok": False, "text": "", "reason": f"{type(exc).__name__}: {exc}"}
            body = (
                report["text"]
                if report.get("ok")
                else f"The run did not produce an answer: {report.get('reason') or 'no reason given'}."
            )
            for piece in split_message(body):
                with contextlib.suppress(Exception):
                    send(chat_id, piece)
        finally:
            with _WORK_LOCK:
                _ACTIVE_WORK.discard(chat_id)

    if background:
        threading.Thread(target=job, name=f"tg-work-{chat_id}", daemon=True).start()
    else:
        job()
    return True


def _queue(cfg: dict[str, Any], *, text: str, chat_id: int, sender: Any, update_id: int, note: str) -> str:
    item = needs_owner.record(
        cfg,
        title=f"Telegram: {text[:80]}",
        detail=f"chat {chat_id}, user {sender}: {text}\n{note}".strip(),
        kind="telegram_request",
        source=f"telegram:{chat_id}:{update_id}",
    )
    return str((item.get("item") or {}).get("id") or "")


def split_message(text: str, limit: int = MAX_REPLY_CHARS) -> list[str]:
    """Telegram refuses more than 4,096 characters; cut at a paragraph, then a line.

    Truncating silently was the old behaviour: a long answer arrived cut in half
    with no sign. Chunks are sent in order so the chat reads as one reply.
    """
    remaining = str(text or "")
    if not remaining:
        return [""]
    chunks: list[str] = []
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip("\n")
    chunks.append(remaining)
    return chunks


def _deliver(
    send: Callable[[int, str], None],
    chat_id: int,
    text: str,
    *,
    update_id: int,
    action: str,
    at: str,
    reply_markup: dict[str, Any] | None = None,
    artifacts: Sequence[str | Path] = (),
    **extra: Any,
) -> dict[str, Any]:
    chunks = split_message(text)
    body = chunks[0] if len(chunks) == 1 else text
    image_paths = [
        Path(p)
        for p in artifacts
        if str(p).strip() and Path(p).is_file() and Path(p).suffix.lower() in _IMAGE_SUFFIXES
    ]
    photo_sender = getattr(send, "send_photo", None)
    delivered = True
    reason = ""
    photos_sent = 0
    text_sent = False

    if image_paths and callable(photo_sender):
        clean_text = str(text or "").strip()
        if clean_text and len(clean_text) > MAX_CAPTION_CHARS:
            for index, chunk in enumerate(chunks):
                try:
                    send_with_markup = getattr(send, "send_message", None)
                    if index == 0 and reply_markup is not None and callable(send_with_markup):
                        send_with_markup(chat_id, chunk, reply_markup=reply_markup)
                    else:
                        send(chat_id, chunk)
                    text_sent = True
                except (NotifyError, OutboundBlockedError) as exc:
                    delivered = False
                    reason = str(exc)
                    if isinstance(exc, OutboundBlockedError):
                        with contextlib.suppress(NotifyError, OutboundBlockedError):
                            send(chat_id, f"Blocked by outbound safety guard: {reason}")
                    break

        if delivered:
            total = len(image_paths)
            for idx, img_path in enumerate(image_paths, start=1):
                if idx == 1 and not text_sent and clean_text and len(clean_text) <= MAX_CAPTION_CHARS:
                    cap = clean_text
                else:
                    cap = f"Generated image {idx}/{total}" if total > 1 else "Generated image"
                try:
                    photo_sender(chat_id, img_path, caption=cap)
                    photos_sent += 1
                except OutboundBlockedError as exc:
                    delivered = False
                    reason = str(exc)
                    with contextlib.suppress(NotifyError, OutboundBlockedError):
                        send(chat_id, f"Image caption blocked by safety guard: {reason}")
                    break
                except Exception as exc:  # noqa: BLE001 - fall back to text notice on sendPhoto error
                    delivered = False
                    reason = str(exc)
                    if not text_sent:
                        with contextlib.suppress(NotifyError, OutboundBlockedError):
                            fallback_note = f"{clean_text}\n(Image delivery failed: {reason})".strip()
                            send(chat_id, fallback_note[:MAX_REPLY_CHARS])
                            text_sent = True
                    break
    else:
        for index, chunk in enumerate(chunks):
            try:
                send_with_markup = getattr(send, "send_message", None)
                if index == 0 and reply_markup is not None and callable(send_with_markup):
                    send_with_markup(chat_id, chunk, reply_markup=reply_markup)
                else:
                    send(chat_id, chunk)
            except OutboundBlockedError as exc:
                delivered = False
                reason = str(exc)
                with contextlib.suppress(NotifyError, OutboundBlockedError):
                    send(chat_id, f"Blocked by outbound safety guard: {reason}")
                break
            except NotifyError as exc:
                delivered = False
                reason = str(exc)
                break

    payload: dict[str, Any] = {
        "ok": True,
        "update_id": update_id,
        "chat_id": chat_id,
        "action": action,
        "reply": body[:MAX_REPLY_CHARS],
        "chunks": len(chunks),
        "delivered": delivered,
        "at": at,
    }
    if image_paths or photos_sent:
        payload["artifacts"] = [str(p) for p in image_paths]
        payload["photos_delivered"] = photos_sent
    payload.update(extra)
    if reason:
        payload["reason"] = reason
    return payload


def handle_update(
    cfg: dict[str, Any],
    update: dict[str, Any],
    *,
    send: Callable[[int, str], None],
    ask: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    now: datetime | None = None,
    work: Callable[..., bool] | None = None,
    build: Callable[..., bool] | None = None,
    route_model: Callable[..., dict[str, Any] | None] | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One allowlisted update: command, decision, confirmed build, read-only work, or one agent turn."""
    at = (now or datetime.now(UTC)).isoformat()
    update_id = int(update.get("update_id") or 0)
    message = update.get("message") or {}
    sender = (message.get("from") or {}).get("id")
    chat_id = (message.get("chat") or {}).get("id")
    text = str(message.get("text") or "").strip()
    if not isinstance(chat_id, int):
        return {"ok": False, "update_id": update_id, "action": "ignored", "reason": "no chat id"}

    if message.get("voice"):
        reply = (
            "Voice transcription requires faster-whisper (not installed on this host yet). "
            "Please send text for now."
            if importlib.util.find_spec("faster_whisper") is None
            else "Voice received, but transcription is not configured in this gateway yet. Please send text for now."
        )
        return _deliver(send, chat_id, reply, update_id=update_id, action="voice", at=at)
    if message.get("photo"):
        photo = message["photo"][-1]
        file_id = str(photo.get("file_id") or "unknown")
        caption = str(message.get("caption") or "").strip()
        reply = f"Photo received (file_id: {file_id})."
        if caption:
            reply += f" Caption: {caption}"
        return _deliver(send, chat_id, reply, update_id=update_id, action="photo", at=at, file_id=file_id)

    if not text:
        return _deliver(
            send, chat_id, UNSUPPORTED_REPLY, update_id=update_id, action="unsupported", at=at
        )

    session = load_session(cfg, chat_id)
    when = now or datetime.now(UTC)
    is_owner = sender in owner_ids(cfg, environ)
    pending = gateway_build.pending_build(session, when) if is_owner else None
    answer = gateway_build.answer_kind(text)
    if "pending_build" in session and not (pending and answer):
        session.pop("pending_build", None)  # any other message, owner-only requests included, withdraws an offer
        save_session(cfg, session)
    if pending and answer:
        session.pop("pending_build", None)
        if answer == "yes":
            started = (build or gateway_build.start_build)(cfg, text=str(pending["text"]), chat_id=chat_id, send=send)
            reply = (
                "Starting it now in a separate copy. I will message you the branch and result when it ends."
                if started
                else "A build is already running; ask again when it has finished."
            )
        else:
            started, reply = False, "Cancelled. Nothing was started."
        session["messages"].append({"role": "user", "text": text, "at": at, "update_id": update_id})
        session["messages"].append({"role": "assistant", "text": reply, "at": at})
        session["updated_at"] = at
        save_session(cfg, session)
        return _deliver(send, chat_id, reply, update_id=update_id, action="build" if started else "build_cancelled", at=at)

    command = _command(text)
    if command is not None:
        _spool_command(cfg, update, command)
        return _deliver(
            send,
            chat_id,
            COMMAND_REPLY,
            update_id=update_id,
            action="command",
            at=at,
            command=command[0],
        )

    routed: dict[str, Any] | None = None
    if route_model is not None:
        parsed_pre = gateway_routing.parse_route_request(cfg, text)
        if gateway_routing.is_routed_readonly_qa(parsed_pre) or not gateway_routing.has_blocked_owner_action(text):
            routed = route_model(cfg, text)
    else:
        parsed_route = gateway_routing.parse_route_request(cfg, text)
        if parsed_route is not None and (
            gateway_routing.is_routed_readonly_qa(parsed_route)
            or not gateway_routing.has_blocked_owner_action(text)
        ):
            routed = gateway_routing.route_and_execute(cfg, text, parsed=parsed_route, env=environ)
    if routed is not None:
            reply_text = str(routed.get("text") or "").strip() or "(completed)"
            artifacts = list(routed.get("artifacts") or [])
            delivered_outcome = _deliver(
                send,
                chat_id,
                reply_text,
                update_id=update_id,
                action="routed",
                at=at,
                artifacts=artifacts,
                route=str(routed.get("route") or ""),
                model=str(routed.get("model") or ""),
                fallback_used=bool(routed.get("fallback_used", False)),
                error_code=str(routed.get("error_code") or "NONE"),
            )
            if delivered_outcome.get("delivered") and routed.get("route") not in (
                "help",
                "catalog",
                "unknown_target",
            ):
                session = load_session(cfg, chat_id)
                stored_reply = (reply_text[:1500] + "…") if len(reply_text) > 1500 else reply_text
                session["messages"].append({"role": "user", "text": text, "at": at, "update_id": update_id})
                session["messages"].append(
                    {
                        "role": "assistant",
                        "text": stored_reply,
                        "at": at,
                        "route": routed.get("route"),
                        "model": routed.get("model"),
                        "artifacts": artifacts,
                    }
                )
                session["created_at"] = session.get("created_at") or at
                session["updated_at"] = at
                save_session(cfg, session)
            return delivered_outcome

    matched = requires_owner(text)
    if matched:
        item_id = _queue(
            cfg,
            text=text,
            chat_id=chat_id,
            sender=sender,
            update_id=update_id,
            note=f"owner-only action matched: {matched}",
        )
        return _deliver(
            send,
            chat_id,
            QUEUED_REPLY,
            update_id=update_id,
            action="queued",
            at=at,
            reply_markup=build_inline_keyboard(item_id),
            needs_owner=item_id,
            matched=matched,
        )

    if is_owner and gateway_build.is_build_request(text):
        session = load_session(cfg, chat_id)
        reply = gateway_build.confirm_reply(text)
        session["pending_build"] = {"text": text, "at": when.isoformat(), "update_id": update_id, "sender": sender}
        session["messages"].append({"role": "user", "text": text, "at": at, "update_id": update_id})
        session["messages"].append({"role": "assistant", "text": reply, "at": at})
        session["updated_at"] = at
        save_session(cfg, session)
        return _deliver(send, chat_id, reply, update_id=update_id, action="build_offered", at=at)

    if is_work_request(text):
        started = (work or start_work)(cfg, text=text, chat_id=chat_id, send=send)
        reply = STARTED_REPLY if started else BUSY_REPLY
        session = load_session(cfg, chat_id)
        session["messages"].append({"role": "user", "text": text, "at": at, "update_id": update_id})
        session["messages"].append({"role": "assistant", "text": reply, "at": at})
        session["updated_at"] = at
        save_session(cfg, session)
        return _deliver(
            send, chat_id, reply, update_id=update_id, action="work" if started else "busy", at=at
        )

    session = load_session(cfg, chat_id)
    prompt = build_prompt(session, text, facts=live_facts(cfg))
    with contextlib.suppress(Exception):
        seen_ids: set[str] = set()
        persona = context_glue.default_persona(cfg) if is_owner else "sparky"
        owner = context_glue.build_owner_context(
            cfg,
            query=text,
            persona=persona,
            seen_ids=seen_ids,
            trust=context_glue.machine_trust(cfg),
        )
        if owner:
            prompt = f"{owner}\n\n{prompt}"
    report = (ask or ask_agent)(cfg, prompt)
    answer = str(report.get("text") or "").strip()
    if not report.get("ok") or not answer or looks_like_refusal(answer):
        reason = str(report.get("reason") or ("refusal" if looks_like_refusal(answer) else "empty answer"))
        item_id = _queue(
            cfg,
            text=text,
            chat_id=chat_id,
            sender=sender,
            update_id=update_id,
            note=f"the agent did not answer: {reason}",
        )
        session["messages"].append({"role": "user", "text": text, "at": at, "update_id": update_id})
        session["messages"].append(
            {"role": "assistant", "text": FAILED_REPLY, "at": at, "queued": True}
        )
        session["updated_at"] = at
        save_session(cfg, session)
        return _deliver(
            send,
            chat_id,
            FAILED_REPLY,
            update_id=update_id,
            action="queued",
            at=at,
            reply_markup=build_inline_keyboard(item_id),
            needs_owner=item_id,
            matched=reason,
        )

    session["messages"].append({"role": "user", "text": text, "at": at, "update_id": update_id})
    session["messages"].append({"role": "assistant", "text": answer, "at": at})
    session["created_at"] = session.get("created_at") or at
    session["updated_at"] = at
    session["agent"] = AGENT
    session["task"] = TASK
    save_session(cfg, session)
    return _deliver(
        send,
        chat_id,
        answer,
        update_id=update_id,
        action="replied",
        at=at,
        model=str(report.get("model") or ""),
    )


def handle_callback_query(
    cfg: dict[str, Any],
    callback: dict[str, Any],
    *,
    send: Callable[[int, str], None],
    answer_callback: Callable[[str, str], None] | None = None,
    environ: dict[str, str] | None = None,
    allowed_senders: set[int] | None = None,
) -> dict[str, Any]:
    """Authorize and record one inline decision from an owner."""
    callback_id = str(callback.get("id") or "")
    sender = (callback.get("from") or {}).get("id")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    data = str(callback.get("data") or "")
    decision, separator, item_id = data.partition(":")
    acknowledgement = "Invalid decision."
    action = "invalid_callback"
    extra: dict[str, Any] = {}

    if not isinstance(chat_id, int):
        result = {"ok": False, "action": action, "reason": "no chat id"}
    elif sender not in (allowed_senders if allowed_senders is not None else owner_ids(cfg, environ)):
        acknowledgement = "Not authorized."
        result = {"ok": False, "chat_id": chat_id, "action": "rejected", "reason": "sender_not_allowlisted"}
    elif not separator or decision not in {"allow", "deny"} or not item_id:
        result = {"ok": False, "chat_id": chat_id, "action": action, "reason": "invalid callback data"}
    else:
        item = next((entry for entry in needs_owner.open_items(cfg) if entry.get("id") == item_id), None)
        if item is None:
            acknowledgement = "This item is no longer open."
            result = {"ok": False, "chat_id": chat_id, "action": "stale_callback", "needs_owner": item_id}
        else:
            resolved = needs_owner.resolve(cfg, item_id)
            if not resolved.get("ok"):
                acknowledgement = "This item is no longer open."
                result = {"ok": False, "chat_id": chat_id, "action": "stale_callback", "needs_owner": item_id}
            else:
                at = datetime.now(UTC).isoformat()
                state = load_state(state_path(cfg))
                decisions = state.setdefault("callback_decisions", [])
                decisions.append(
                    {
                        "needs_owner": item_id,
                        "decision": decision,
                        "sender": sender,
                        "at": at,
                    }
                )
                state["callback_decisions"] = decisions[-SEEN_LIMIT:]
                save_state(state_path(cfg), state)
                action = "allowed" if decision == "allow" else "denied"
                title = str(item.get("title") or item_id)
                acknowledgement = f"{'Allowed' if decision == 'allow' else 'Not now'}: {title}"
                result = {
                    "ok": True,
                    "chat_id": chat_id,
                    "action": action,
                    "needs_owner": item_id,
                    "decision": decision,
                    "acknowledgment": acknowledgement,
                    "at": at,
                }

    if answer_callback is not None and callback_id:
        answer_callback(callback_id, acknowledgement)
    if isinstance(chat_id, int):
        sent = _deliver(
            send,
            chat_id,
            acknowledgement,
            update_id=int(message.get("message_id") or 0),
            action=str(result.get("action") or action),
            at=datetime.now(UTC).isoformat(),
            **extra,
        )
        result["delivered"] = sent["delivered"]
        result["reply"] = acknowledgement
    return result


def poll_once(
    cfg: dict[str, Any],
    transport: Updates,
    *,
    send: Callable[[int, str], None],
    ask: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    work: Callable[..., bool] | None = None,
    answer_callback: Callable[[str, str], None] | None = None,
    route_model: Callable[..., dict[str, Any] | None] | None = None,
    environ: dict[str, str] | None = None,
    allow: set[int] | None = None,
    now: datetime | None = None,
    limit: int = 20,
    timeout_s: int = 0,
) -> dict[str, Any]:
    """One poll: dedupe, allowlist, then hand each accepted update to the agent."""
    moment = now or datetime.now(UTC)
    path = state_path(cfg)
    state = load_state(path)
    permitted = allow if allow is not None else owner_ids(cfg, environ)
    offset = int(state.get("offset") or 0)
    seen = [int(value) for value in state.get("seen") or [] if str(value).lstrip("-").isdigit()]
    outcomes: list[dict[str, Any]] = []
    accepted = rejected = duplicates = 0

    try:
        updates = transport.get_updates(offset, limit=limit, timeout_s=timeout_s)
    except RuntimeError as exc:
        return {"ok": False, "reason": str(exc), "fetched": 0, "outcomes": outcomes}

    for update in updates:
        update_id = int(update.get("update_id") or 0)
        offset = max(offset, update_id + 1)
        if update_id in seen:
            duplicates += 1
            outcomes.append({"update_id": update_id, "action": "duplicate"})
            continue
        seen.append(update_id)
        # Persist the id before the turn. A crash between the reply and the final
        # save would otherwise answer the same message twice on redelivery.
        state["offset"] = offset
        state["seen"] = seen[-SEEN_LIMIT:]
        save_state(path, state)
        is_callback = isinstance(update.get("callback_query"), dict)
        callback = update.get("callback_query") or {}
        message = callback.get("message") or {} if is_callback else update.get("message") or {}
        sender = (callback.get("from") or {}).get("id") if is_callback else (message.get("from") or {}).get("id")
        if not permitted or sender not in permitted:
            rejected += 1
            outcomes.append(
                {
                    "update_id": update_id,
                    "action": "rejected",
                    "reason": "no_allowlist" if not permitted else "sender_not_allowlisted",
                }
            )
            continue
        chat_id = (message.get("chat") or {}).get("id")
        text = str(message.get("text") or message.get("caption") or "").strip()
        # Persist the in-flight turn before the model runs. Without this, a
        # SIGKILL or `systemctl stop` mid-turn consumed the update id and the
        # owner silently got no reply at all; `recover_pending` announces it on
        # the next start instead of pretending the turn never happened.
        state["pending_turn"] = {
            "update_id": update_id,
            "chat_id": chat_id,
            "text": text[:500],
            "at": moment.isoformat(),
        }
        save_state(path, state)
        try:
            if is_callback:
                outcome = handle_callback_query(
                    cfg,
                    callback,
                    send=send,
                    answer_callback=answer_callback,
                    environ=environ,
                    allowed_senders=permitted,
                )
            else:
                outcome = handle_update(
                    cfg,
                    update,
                    send=send,
                    ask=ask,
                    now=moment,
                    work=work,
                    route_model=route_model,
                    environ=environ,
                )
        except Exception as exc:  # noqa: BLE001 - one bad turn must not stop the poller
            reason = f"{type(exc).__name__}: {exc}"
            item_id = _queue(
                cfg,
                text=text or "<no text>",
                chat_id=chat_id,
                sender=sender,
                update_id=update_id,
                note=f"the gateway raised: {reason}",
            )
            if isinstance(chat_id, int):
                with contextlib.suppress(NotifyError):
                    send(chat_id, FAILED_REPLY)
            outcome = {
                "ok": True,
                "update_id": update_id,
                "chat_id": chat_id,
                "action": "error",
                "reason": reason,
                "needs_owner": item_id,
            }
        state.pop("pending_turn", None)
        save_state(path, state)
        accepted += 1
        outcomes.append(outcome)

    state["offset"] = offset
    state["seen"] = seen[-SEEN_LIMIT:]
    state["last_update_id"] = offset - 1 if offset else state.get("last_update_id")
    state["accepted"] = int(state.get("accepted") or 0) + accepted
    state["rejected"] = int(state.get("rejected") or 0) + rejected
    state["duplicates"] = int(state.get("duplicates") or 0) + duplicates
    state["last_poll_at"] = moment.isoformat()
    save_state(path, state)
    return {
        "ok": True,
        "fetched": len(updates),
        "accepted": accepted,
        "rejected": rejected,
        "duplicates": duplicates,
        "offset": offset,
        "outcomes": outcomes,
        "reason": "",
    }


# ---------------------------------------------------------------------------
# Status and serving
# ---------------------------------------------------------------------------
def recover_pending(
    cfg: dict[str, Any],
    *,
    send: Callable[[int, str], None],
    out: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Announce a turn a restart interrupted, then clear the marker.

    A reply that is already in the session means the turn finished and the
    process died before clearing the marker, so that case stays silent.
    """
    path = state_path(cfg)
    state = load_state(path)
    pending = state.get("pending_turn")
    if not isinstance(pending, dict):
        return {"ok": True, "pending": False}

    update_id = int(pending.get("update_id") or 0)
    chat_id = pending.get("chat_id")
    answered = False
    if isinstance(chat_id, int):
        messages = load_session(cfg, chat_id).get("messages") or []
        for index, message in enumerate(messages):
            if message.get("role") != "user":
                continue
            if int(message.get("update_id") or 0) != update_id:
                continue
            answered = (
                index + 1 < len(messages)
                and messages[index + 1].get("role") == "assistant"
            )
            break

    notified = False
    if not answered and isinstance(chat_id, int):
        try:
            send(chat_id, RESTARTED_REPLY)
            notified = True
        except Exception as exc:  # noqa: BLE001 - keep the marker for the next start
            out(f"pending turn {update_id} could not be announced: {exc}")
            return {
                "ok": False,
                "pending": True,
                "update_id": update_id,
                "notified": False,
            }
    state.pop("pending_turn", None)
    state["last_recovered_update_id"] = update_id
    save_state(path, state)
    return {
        "ok": True,
        "pending": True,
        "update_id": update_id,
        "answered": answered,
        "notified": notified,
    }


def status(cfg: dict[str, Any], environ: dict[str, str] | None = None) -> dict[str, Any]:
    env = environ if environ is not None else service_environ(cfg)
    ids = owner_ids(cfg, env)
    state = load_state(state_path(cfg))
    return {
        "ok": True,
        "bot_configured": bool(token(env)),
        "token_env": TELEGRAM_TOKEN_ENV,
        "allowlist": {
            "count": len(ids),
            "ids": sorted(ids),
            "env": [name for name in (OWNER_IDS_ENV, OWNER_ID_ENV) if env.get(name)],
            "config": sorted(
                int(value)
                for value in (config_mod.get(cfg, "daemon", "telegram", "owner_ids", default=[]) or [])
                if str(value).lstrip("-").isdigit()
            ),
        },
        "agent": AGENT,
        "task": TASK,
        # The CLI runs from whatever checkout invoked it, which may be ahead of
        # the daemon. Report the commit the running gateway persisted at start.
        "commit": state.get("commit") or commit(),
        "started_at": state.get("started_at"),
        "last_update_id": state.get("last_update_id"),
        "last_poll_at": state.get("last_poll_at"),
        "sessions": session_count(cfg),
        "needs_owner_open": len(needs_owner.open_items(cfg)),
        "state_path": str(state_path(cfg)),
        "sessions_dir": str(sessions_dir(cfg)),
    }


def telegram_sender(
    environ: dict[str, str] | None = None,
    *,
    cfg: dict[str, Any] | None = None,
) -> Callable[[int, str], None]:
    """Outbound through the Telegram API, including optional inline markup."""
    env = environ if environ is not None else os.environ
    bot_token = token(env)
    if not bot_token:
        raise NotifyError(f"{TELEGRAM_TOKEN_ENV} is not set; replies cannot be sent")

    def send(chat_id: int, text: str) -> None:
        TelegramNotifier(bot_token, str(chat_id)).send(text, cfg=cfg)

    def send_with_markup(
        chat_id: int, text: str, *, reply_markup: dict[str, Any]
    ) -> None:
        send_message(chat_id, text, reply_markup=reply_markup, environ=env, cfg=cfg)

    def _send_photo(chat_id: int, photo_path: str | Path, *, caption: str = "") -> None:
        send_photo(chat_id, photo_path, caption=caption, environ=env, cfg=cfg)

    send.send_message = send_with_markup  # type: ignore[attr-defined]
    send.send_photo = _send_photo  # type: ignore[attr-defined]
    return send


def serve(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    once: bool = False,
    interval: float = 2.0,
    timeout_s: int = 25,
    limit: int = 20,
    environ: dict[str, str] | None = None,
    transport: Updates | None = None,
    send: Callable[[int, str], None] | None = None,
    ask: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    max_polls: int | None = None,
) -> int:
    """Run the consumer, or report what it would do without touching Telegram."""
    env = environ if environ is not None else service_environ(cfg)
    if dry_run:
        payload = status(cfg, env)
        payload["dry_run"] = True
        payload["network"] = "none: no getUpdates call, no message sent"
        out(json.dumps(payload, indent=2))
        return 0

    ids = owner_ids(cfg, env)
    if not ids:
        out(
            f"refusing to poll: no allowlist. Set {OWNER_IDS_ENV} or "
            "daemon.telegram.owner_ids; an empty allowlist refuses every sender."
        )
        return 2
    if not token(env):
        out(f"refusing to poll: {TELEGRAM_TOKEN_ENV} is not set")
        return 2

    locked, handle = acquire_lock(lock_path(cfg))
    if not locked:
        out(
            f"refusing to poll: {lock_path(cfg)} is held by another gateway. "
            "Two consumers split one update stream; stop the other one first."
        )
        return 3

    try:
        active_send = send or telegram_sender(env, cfg=cfg)
        active_transport = transport or TelegramUpdates(token(env))
        answer_callback = lambda callback_id, text: _api(  # noqa: E731
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text},
            environ=env,
            cfg=cfg,
        )
        started = load_state(state_path(cfg))
        started["commit"] = commit()
        started["started_at"] = datetime.now(UTC).isoformat()
        save_state(state_path(cfg), started)
        out(f"gateway starting from commit {commit() or 'unknown'}; {lock_path(cfg)}")
        try:
            recovered = recover_pending(cfg, send=active_send, out=out)
            if recovered.get("pending"):
                out(json.dumps({"recovered_turn": recovered}, sort_keys=True))
        except Exception as exc:  # noqa: BLE001 - recovery must not stop the poller
            out(f"could not recover a pending turn: {type(exc).__name__}: {exc}")
        failures = 0
        served = 0
        while True:
            result = poll_once(
                cfg,
                active_transport,
                send=active_send,
                ask=ask,
                answer_callback=answer_callback,
                environ=env,
                limit=limit,
                timeout_s=timeout_s,
            )
            out(json.dumps(result, indent=2))
            if not result["ok"]:
                reason = str(result.get("reason") or "")
                if "HTTP 409" in reason:
                    # Another process is polling this bot. Backing off here would
                    # keep two consumers alive, and the split stream loses replies.
                    out("refusing to poll: Telegram reports another consumer (HTTP 409)")
                    return 3
                failures += 1
                if once:
                    return 1
                delay = min(RETRY_MAX_S, RETRY_BASE_S * (2 ** (failures - 1)))
                # A reset connection is a wait, not a crash: exiting here made
                # systemd spend RestartSec=30 s before the only assistant was
                # back, for a blip the process can absorb itself.
                out(f"poll failed ({failures} in a row): {reason}; retrying in {delay:g}s")
                sleep(delay)
                continue
            failures = 0
            served += 1
            if once or (max_polls is not None and served >= max_polls):
                return 0
            sleep(max(0.5, interval))
    finally:
        release_lock(handle)
