"""Build the retry note for a failed plan step."""
from __future__ import annotations

import subprocess
from pathlib import Path

TAIL_CHARS = 4000


def changed_files(workspace: Path) -> str:
    """Return git diff --stat HEAD plus one line per untracked file, or empty string on failure."""
    try:
        diff_result = subprocess.run(
            ["git", "-C", str(workspace), "diff", "--stat", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        untracked_result = subprocess.run(
            ["git", "-C", str(workspace), "ls-files", "--others", "--exclude-standard"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if diff_result.returncode != 0 or untracked_result.returncode != 0:
            return ""
        parts = []
        if diff_result.stdout.strip():
            parts.append(diff_result.stdout.strip())
        if untracked_result.stdout.strip():
            parts.append(untracked_result.stdout.strip())
        return "\n".join(parts)
    except (subprocess.TimeoutExpired, OSError):
        return ""


def head_moved(workspace: Path, base: str) -> str:
    """Return the short sha of HEAD when base is set and HEAD is not base, else "".

    Used to detect commits the model made itself during a step, which leave
    nothing for run_plan's own commit call to commit.
    """
    if not base:
        return ""
    try:
        res = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    if res.returncode != 0:
        return ""
    head = res.stdout.strip()
    if head and not base.startswith(head):
        return head
    return ""


def head_full(workspace: Path) -> str:
    """Return the full sha of HEAD, or "" when git fails or there is no commit yet."""
    try:
        res = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def retry_note(last_code: int, check_output: str, changed: str, gate_failures: list) -> str:
    """Build the text added to the prompt for a retry."""
    parts = [
        f"\n\nAn earlier try ended with exit code {last_code}; look at what is already done before changing anything."
    ]
    if check_output:
        parts.append(f"\n\nThe check's output from the last try (its last {TAIL_CHARS:,} characters):\n{check_output[-TAIL_CHARS:]}")
    if changed:
        parts.append(f"\n\nFiles changed so far:\n{changed}")
    if gate_failures:
        parts.append("\n\nGate failures from the last try:\n")
        for gf in gate_failures[-4:]:
            parts.append(f"- {gf.name}: {gf.outcome}: {gf.detail[-TAIL_CHARS:]}")
    return "".join(parts)