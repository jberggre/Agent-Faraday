"""Build requests from Telegram: confirm first, then work in an isolated copy.

A chat message may ask Faraday to build something while the owner is away, but it
never writes to the repository itself. The flow is:

1. a message that starts like a build request is stored as *pending* and answered
   with what would happen, not started;
2. only an explicit "yes" from the same chat, within `PENDING_TTL_S`, starts it;
3. the run happens in a new git worktree on its own branch, inside the sandbox
   (`approve="sandboxed"`), so the main checkout is never touched;
4. the owner is told the branch and folder. Nothing is committed, merged or pushed.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod

BUILD_PATTERN = re.compile(
    r"^\s*(?:please\s+)?(?:build|make|create|implement|write|add|fix|set\s+up)\b\s*\S",
    re.IGNORECASE,
)
YES = {"yes", "y", "yes.", "go", "go ahead", "start", "do it", "confirm"}
NO = {"no", "n", "no.", "cancel", "stop", "never mind", "nevermind"}
PENDING_TTL_S = 30 * 60
BUILD_TIMEOUT_S = 3000.0
BRANCH_PREFIX = "tg-build/"
_ACTIVE: set[str] = set()
_LOCK = threading.Lock()


def is_build_request(text: str) -> bool:
    return bool(BUILD_PATTERN.search(text or ""))


def confirm_reply(text: str) -> str:
    return (
        f"Here is what I would do: {text.strip()[:300]}\n\n"
        "It would run in a separate copy of the repository on its own branch, inside the sandbox. "
        "Nothing is committed, merged or pushed, and the main checkout is not touched. "
        "Reply yes to start it, or no to cancel. I will not start anything until you say yes "
        f"(this offer lapses in {PENDING_TTL_S // 60} minutes)."
    )


def answer_kind(text: str) -> str:
    lowered = str(text or "").strip().lower()
    return "yes" if lowered in YES else "no" if lowered in NO else ""


def pending_build(session: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    """The still-valid pending request of this chat, or None (an old one is dropped)."""
    pending = session.get("pending_build")
    if not isinstance(pending, dict):
        return None
    try:
        asked = datetime.fromisoformat(str(pending.get("at")))
    except ValueError:
        return None
    return pending if (now - asked).total_seconds() <= PENDING_TTL_S else None


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)


def make_worktree(repo: Path, folder: Path, stamp: str) -> tuple[Path, str]:
    """A new worktree of `repo` at HEAD on branch tg-build/<stamp>; returns (path, branch)."""
    branch = f"{BRANCH_PREFIX}{stamp}"
    path = folder / stamp
    folder.mkdir(parents=True, exist_ok=True)
    done = _git(repo, "worktree", "add", "-b", branch, str(path), "HEAD")
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout).strip().splitlines()[-1:][0] if (done.stderr or done.stdout).strip() else "git worktree add failed")
    venv = repo / ".venv"
    if venv.is_dir() and not (path / ".venv").exists():
        with contextlib.suppress(OSError):
            (path / ".venv").symlink_to(venv)
    return path, branch


def changed_files(path: Path) -> list[str]:
    done = _git(path, "status", "--short")
    return [line[3:] for line in done.stdout.splitlines() if line.strip() and not line[3:].startswith(".venv")]


def run_build(cfg: dict[str, Any], text: str, workspace: Path, **runtime_kwargs: Any) -> dict[str, Any]:
    """One real build run in `workspace` (a worktree), sandboxed; returns {ok, text, reason}."""
    from . import headless

    out = io.StringIO()
    code = headless.run_headless(
        cfg,
        text,
        str(workspace),
        agent=str(config_mod.get(cfg, "gateway", "build_agent", default="builder")),
        mode="build",
        approve="sandboxed",
        fmt="json",
        timeout_s=BUILD_TIMEOUT_S,
        out=out,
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


def start_build(
    cfg: dict[str, Any],
    *,
    text: str,
    chat_id: int,
    send: Callable[[int, str], None],
    repo: Path | None = None,
    run: Callable[..., dict[str, Any]] | None = None,
    background: bool = True,
    now: datetime | None = None,
) -> bool:
    """Start the confirmed build. Returns False when one is already running."""
    key = "build"
    with _LOCK:
        if key in _ACTIVE:
            return False
        _ACTIVE.add(key)
    repo = repo or Path(str(config_mod.get(cfg, "gateway", "workspace", default="") or config_mod.REPO_ROOT))
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%f")
    folder = config_mod.data_dir(cfg) / "telegram_builds"

    def tell(body: str) -> None:
        with contextlib.suppress(Exception):
            send(chat_id, body)

    def job() -> None:
        try:
            try:
                path, branch = make_worktree(repo, folder, stamp)
            except Exception as exc:  # noqa: BLE001 - the owner must hear why nothing started
                tell(f"I could not start the build: {exc}. Nothing was changed.")
                return
            try:
                report = (run or run_build)(cfg, text, path)
            except Exception as exc:  # noqa: BLE001
                report = {"ok": False, "text": "", "reason": f"{type(exc).__name__}: {exc}"}
            files = changed_files(path)
            head = (
                report["text"]
                if report.get("ok")
                else f"The build run did not finish: {report.get('reason') or 'no reason given'}."
            )
            tell(
                f"{head}\n\nBranch {branch}, folder {path}. "
                f"{len(files)} file(s) changed" + (f": {', '.join(files[:8])}" if files else "") + ". "
                "Nothing is committed, merged or pushed; look at it when you are back."
            )
        finally:
            with _LOCK:
                _ACTIVE.discard(key)

    if background:
        try:
            threading.Thread(target=job, name=f"tg-build-{chat_id}", daemon=True).start()
        except Exception:
            with _LOCK:
                _ACTIVE.discard(key)  # a thread that never started must not block every later build
            raise
    else:
        job()
    return True
