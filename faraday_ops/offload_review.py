"""Review-state proofs, capability checks and the copy guard.

A review state must not count until it has been proved on this machine for the
CLI version installed now.  This module owns the proofs file, the
``review_capable`` / ``status_line`` / ``review_provider`` helpers and the
throwaway-copy context manager used by the ``copy`` guard.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import paths
from .offload_config import OffloadError, Provider

PROOFS_FILE = "review_proofs.json"

# ---------------------------------------------------------------------------
# Version cache
# ---------------------------------------------------------------------------
_version_cache: dict[tuple[str, ...], str] = {}


def clear_version_cache() -> None:
    """Empty the per-argv version cache."""
    _version_cache.clear()


# ---------------------------------------------------------------------------
# Proofs file
# ---------------------------------------------------------------------------

def load_proofs() -> dict[str, dict]:
    """Return the proofs dict, or {} when the file is missing or unreadable."""
    try:
        data = json.loads((paths.home() / "state" / PROOFS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def save_proof(
    name: str,
    *,
    version: str,
    ok: bool,
    detail: str = "",
    now: datetime | None = None,
) -> dict:
    """Store a proof entry and write the file atomically.  Returns the entry."""
    if now is None:
        now = datetime.now(UTC)
    entry = {
        "version": version,
        "ok": ok,
        "at": now.isoformat(timespec="seconds"),
        "detail": detail,
    }
    data = load_proofs()
    data[name] = entry
    target = paths.home() / "state" / PROOFS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".review_proofs.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return entry


# ---------------------------------------------------------------------------
# CLI version
# ---------------------------------------------------------------------------

def cli_version(provider: Provider, *, runner: Any = subprocess.run) -> str:
    """Run the provider's probe command and return the first output line.

    Returns "" on any failure, and also when ``FARADAY_NO_HELPER_PROBE=1``
    (the owner's rule: a test run never starts a real helper).
    """
    if os.environ.get("FARADAY_NO_HELPER_PROBE") == "1":
        return ""
    argv = (provider.command[0], *provider.probe_args)
    if argv in _version_cache:
        return _version_cache[argv]
    try:
        result = runner(list(argv), capture_output=True, text=True, timeout=20)
        if result.returncode == 0 and result.stdout:
            line = result.stdout.strip().split("\n")[0].strip()
            if line:
                _version_cache[argv] = line
                return line
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return ""


# ---------------------------------------------------------------------------
# Review-capable
# ---------------------------------------------------------------------------

def review_capable(
    cfg: dict[str, Any],
    provider: Provider,
    *,
    version: str | None = None,
    runner: Any = subprocess.run,
) -> tuple[bool, str]:
    """Return (capable, reason) for *provider* in review state."""
    if provider.read_only:
        return True, "read-only provider"
    if provider.review is None:
        return False, "no proved review state"
    proofs = load_proofs()
    proof = proofs.get(provider.name)
    if proof is None or not proof.get("ok"):
        return False, "no proved review state"
    if version is None:
        version = cli_version(provider, runner=runner)
    if proof.get("version") != version:
        return False, "no proved review state: the CLI changed since it was proved, prove again"
    at = str(proof.get("at", ""))
    date = at[:10] if len(at) >= 10 else at
    return True, f"review state proved {date}"


def status_line(
    cfg: dict[str, Any],
    provider: Provider,
    *,
    version: str | None = None,
    runner: Any = subprocess.run,
) -> str:
    """Human-readable one-liner for the doctor / helper status."""
    if provider.read_only:
        return "reviews: read-only"
    capable, reason = review_capable(cfg, provider, version=version, runner=runner)
    if capable:
        # Extract the date from the reason
        date = reason.replace("review state proved ", "")
        return f"reviews: proved {date}"
    if "CLI changed" in reason:
        return "reviews: CLI changed, prove again"
    return "reviews: not proved"


# ---------------------------------------------------------------------------
# review_provider
# ---------------------------------------------------------------------------

def review_provider(provider: Provider) -> Provider:
    """Return a Provider whose command and timeout come from the review block."""
    if provider.review is None:
        raise OffloadError(f"provider {provider.name} has no review state")
    timeout_s = provider.review.timeout_s if provider.review.timeout_s is not None else provider.timeout_s
    return dataclasses.replace(
        provider,
        command=provider.review.command,
        timeout_s=timeout_s,
    )


# ---------------------------------------------------------------------------
# Copy guard
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def copied_workspace(src: str | Path):
    """Copy *src* into a throwaway temp folder, yield its path, then remove it.

    Symlinks are preserved; ``.venv``, ``node_modules``, ``__pycache__`` and
    ``.pytest_cache`` are excluded.  The copy is always removed, even when the
    body raises.
    """
    src = Path(src)
    copy_path = Path(tempfile.mkdtemp(prefix="faraday-review-"))
    try:
        shutil.copytree(
            src,
            copy_path,
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__", ".pytest_cache"),
        )
        yield copy_path
    finally:
        shutil.rmtree(copy_path, ignore_errors=True)