"""Brief files handed to helpers, and the blocker scan of their replies."""
from __future__ import annotations

import contextlib
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from .offload_config import OffloadError, Provider, _offload_cfg

BLOCKER_RE = re.compile(r"^[ \t]*BLOCKED:[ \t]*(\S.*)$", re.MULTILINE | re.IGNORECASE)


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
