"""Process helpers for helper runs: the tty, stopping a run, transcripts and batch results."""
from __future__ import annotations

import codecs
import contextlib
import json
import os
import re
import signal
import subprocess
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import helper_state
from . import quota_pools
from .offload_brief import _brief_lines, find_blocker
from .offload_config import BRIEF_TOKEN, Provider

# What a brief provider is told on argv (or typed at it). Deliberately does not
# contain a literal "BLOCKED:" line: a tty echoes this text back, and the blocker
# scan must not match its own instruction.
BRIEF_INSTRUCTION = (
    f"Read the file {BRIEF_TOKEN} and follow its instructions exactly. "
    "Do not ask questions, do not wait for input, and do not request approval; "
    "if you cannot finish, stop and print one final line starting with the word "
    "BLOCKED and a colon, then the reason."
)

# A TUI redraws with CSI/OSC sequences; the transcript is the readable text.
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

OSC_RE = re.compile(r"\x1b\][^\x07]*(?:\x07|\x1b\\)")

STDOUT_HEAD = 16_000

STDERR_TAIL = 4_000

# A provider CLI that dies on a network blip (measured 2026-11-28: OpenCode, "EPROTO:
# The TLS handshake failed", twice in one task) is retried, not written off. Only these
# transport errors count; a real failure, a timeout and a cancel never retry.
TRANSIENT_RE = re.compile(
    r"(EPROTO|TLS handshake|ECONNRESET|ETIMEDOUT|EAI_AGAIN|ENETUNREACH|socket hang up"
    r"|fetch failed|502 Bad Gateway|503 Service Unavailable)",
    re.IGNORECASE,
)

_MODEL_GONE = re.compile(
    r"(?i)^(?:error:|\w*ModelNotFoundError:).*\b(?:unknown model:? ['\"]?(?P<a>[\w./:-]+)"
    r"|model ['\"]?(?P<b>[\w./:-]+)['\"]? (?:is )?not (?:found|recognized))"
)


def _transcript_stamp(path: Path) -> datetime | None:
    """The `YYYYmmddTHHMMSS` prefix `_write_transcript` puts on every file."""
    try:
        return datetime.strptime(path.name[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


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


def _is_transient(result: dict[str, Any]) -> bool:
    if result.get("ok") or result.get("timed_out") or result.get("cancelled"):
        return False
    if result.get("exit_code") in (None, 0):
        return False
    tail = str(result.get("stderr") or "")[-4000:]
    return bool(TRANSIENT_RE.search(tail))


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
