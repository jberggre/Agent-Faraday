"""Inbound Telegram: the owner's commands, and nothing else.

The bot does not act. It authenticates a **user id** against an allowlist, drops a
duplicate `update_id`, and appends the command to `commands.jsonl`. The daemon
drains that file at the top of its next tick, so:

* a Telegram outage cannot stall work, and a daemon restart cannot lose a queued
  command (the spool is a file, not a callback);
* a forged sender is rejected before anything is written;
* a replayed update is applied once, by construction rather than by hope.

`/approve` closes a `needs_owner` item and echoes its digest. It never merges,
pushes or sends.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:  # POSIX; the daemon claims the spool under the same lock
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX dev shells
    fcntl = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    # The unit runs this file directly, not as a module; without this the
    # package is not importable and the service dies on its first line.
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops import config as config_mod

TOKEN_ENV = "FARADAY_TELEGRAM_TOKEN"
OWNER_ENV = "FARADAY_TELEGRAM_OWNER_ID"
COMMANDS_NAME = "commands.jsonl"
STATE_NAME = "telegram_state.json"
SEEN_LIMIT = 500
# `/desktop` creates a time-boxed grant and `/look`, `/click`, `/type`, `/key`
# act inside it. The allowlist here is the same one that guards every command:
# the sender must be an owner user id, or nothing reaches the spool.
COMMANDS = (
    "pause",
    "resume",
    "skip",
    "focus",
    "status",
    "research",
    "approve",
    "desktop",
    "look",
    "click",
    "type",
    "key",
)


def state_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / STATE_NAME


def commands_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / COMMANDS_NAME


def _int_set(text: str) -> set[int]:
    values: set[int] = set()
    for chunk in str(text or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            values.add(int(chunk))
    return values


def allowed_ids(
    cfg: dict[str, Any], environ: dict[str, str] | None = None
) -> set[int]:
    """User ids, never a chat id: a chat is shared and its id is not a secret."""
    env = environ if environ is not None else os.environ
    ids = _int_set(env.get(OWNER_ENV, ""))
    configured = config_mod.get(cfg, "daemon", "telegram", "owner_ids", default=[]) or []
    for value in configured:
        try:
            ids.add(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def parse_command(text: str) -> tuple[str, str]:
    """`/pause@faraday_bot 2h` -> ("pause", "2h")."""
    raw = str(text or "").strip()
    if not raw.startswith("/"):
        return "", ""
    head, _, tail = raw.partition(" ")
    command = head[1:].split("@", 1)[0].strip().lower()
    return command, tail.strip()


def load_state(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"offset": 0, "seen": [], "rejected": 0, "accepted": 0}
    return parsed if isinstance(parsed, dict) else {"offset": 0, "seen": [], "rejected": 0, "accepted": 0}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


class Transport:
    """The two calls this file makes. Injected in tests; real only when a bot is set."""

    api = "https://api.telegram.org/bot{token}/{method}"

    def __init__(self, token: str, *, timeout: float = 35.0) -> None:
        self.token = token
        self.timeout = timeout

    def get_updates(self, offset: int, *, limit: int = 20, timeout_s: int = 0) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {"offset": offset, "limit": limit, "timeout": timeout_s, "allowed_updates": "message"}
        )
        url = f"{self.api.format(token=self.token, method='getUpdates')}?{query}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"getUpdates failed: {exc}") from exc
        return list(payload.get("result") or [])

    def send(self, chat_id: int, text: str) -> None:
        data = urllib.parse.urlencode(
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
        ).encode("utf-8")
        request = urllib.request.Request(
            self.api.format(token=self.token, method="sendMessage"),
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout):
            return


def append_command(path: Path, record: dict[str, Any]) -> None:
    """Append one command under the lock the daemon takes to claim the spool.

    The daemon renames the spool to `.processing` while holding that lock, so
    an append that waited for it re-checks that its handle is still the file at
    `path` and reopens if not; the line then lands in the fresh spool instead
    of in one that is about to be deleted.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True) + "\n"
    for _ in range(20):
        with path.open("a", encoding="utf-8") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    current = os.stat(path).st_ino
                except FileNotFoundError:
                    current = None
                if current != os.fstat(handle.fileno()).st_ino:
                    continue
                handle.write(line)
                handle.flush()
                return
            finally:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    raise OSError(f"{path} kept moving while a command was appended")


def poll(
    cfg: dict[str, Any],
    transport: Any,
    *,
    now: datetime | None = None,
    state_override: str | os.PathLike[str] | None = None,
    commands_override: str | os.PathLike[str] | None = None,
    allowed: set[int] | None = None,
    environ: dict[str, str] | None = None,
    limit: int = 20,
    timeout_s: int = 0,
) -> dict[str, Any]:
    """One long-poll: reject strangers, dedupe, spool commands for the daemon."""
    moment = now or datetime.now(UTC)
    path = state_path(cfg, state_override)
    state = load_state(path)
    permitted = allowed if allowed is not None else allowed_ids(cfg, environ)
    accepted = rejected = ignored = duplicates = 0
    offset = int(state.get("offset") or 0)
    seen = [int(value) for value in state.get("seen") or [] if str(value).lstrip("-").isdigit()]

    try:
        updates = transport.get_updates(offset, limit=limit, timeout_s=timeout_s)
    except RuntimeError as exc:
        return {"ok": False, "reason": str(exc), "fetched": 0, "accepted": 0, "rejected": 0}

    for update in updates:
        update_id = int(update.get("update_id") or 0)
        offset = max(offset, update_id + 1)
        message = update.get("message") or {}
        sender = (message.get("from") or {}).get("id")
        chat_id = (message.get("chat") or {}).get("id")
        text = str(message.get("text") or "")
        if update_id in seen:
            duplicates += 1
            continue
        if permitted and sender not in permitted:
            # Not "/ignore": a stranger's message is counted and dropped.
            rejected += 1
            seen.append(update_id)
            continue
        if not permitted:
            # No allowlist configured is not "anyone": it is "nobody".
            rejected += 1
            seen.append(update_id)
            continue
        command, argument = parse_command(text)
        if command not in COMMANDS:
            ignored += 1
            seen.append(update_id)
            continue
        append_command(
            commands_path(cfg, commands_override),
            {
                "at": moment.isoformat(),
                "command": command,
                "argument": argument,
                "user_id": sender,
                "chat_id": chat_id,
                "update_id": update_id,
            },
        )
        accepted += 1
        seen.append(update_id)

    state["offset"] = offset
    state["seen"] = seen[-SEEN_LIMIT:]
    state["accepted"] = int(state.get("accepted") or 0) + accepted
    state["rejected"] = int(state.get("rejected") or 0) + rejected
    state["last_poll_at"] = moment.isoformat()
    save_state(path, state)
    return {
        "ok": True,
        "fetched": len(updates),
        "accepted": accepted,
        "rejected": rejected,
        "ignored": ignored,
        "duplicates": duplicates,
        "offset": offset,
        "reason": "",
    }


def from_env(environ: dict[str, str] | None = None) -> Any:
    env = environ if environ is not None else os.environ
    token = env.get(TOKEN_ENV, "")
    if not token:
        raise RuntimeError(f"{TOKEN_ENV} is not set; inbound commands are off")
    return Transport(token)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="telegram_control", description="Inbound Telegram commands for the Faraday daemon"
    )
    parser.add_argument("--once", action="store_true", help="one poll, then exit (timer-friendly)")
    parser.add_argument("--interval", type=float, default=2.0, help="seconds between polls")
    parser.add_argument("--timeout", type=int, default=25, help="long-poll seconds")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as exc:
        print(f"[telegram] {exc}", file=sys.stderr)
        return 2
    try:
        transport = from_env()
    except RuntimeError as exc:
        print(f"[telegram] {exc}", file=sys.stderr)
        return 2
    if not allowed_ids(cfg):
        print(
            f"[telegram] {OWNER_ENV} is not set; every message would be rejected",
            file=sys.stderr,
        )
        return 2

    def once() -> dict[str, Any]:
        result = poll(cfg, transport, timeout_s=args.timeout)
        if not result["ok"]:
            print(f"[telegram] {result['reason']}", file=sys.stderr)
        return result

    if args.once:
        return 0 if once()["ok"] else 1
    while True:
        once()
        time.sleep(max(0.5, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
