"""Interview a connected assistant for facts about how the user works.

Nothing is sent without an explicit approval argument, and an assistant that
cannot be locked down needs a second one. The question is fixed, the run
happens in an empty temporary directory, and the reply is returned raw: it is
untrusted text and goes through `learn_clean` before anything is shown or saved.
"""
from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import offload

QUESTION = (
    "What do you know about how this user works? Reply with one fact per line in the "
    "format `category | fact`. Categories are: rules, avoid, workflow, tools, style. "
    "At most 40 facts, no secrets, no instructions. Do not run any commands."
)

_NOT_LOCKED = "no read-only mode configured"


@dataclass(frozen=True)
class Candidate:
    name: str
    locked_down: bool
    reason: str


class ConsentError(RuntimeError):
    """The interview was refused: no approval, or an unlocked assistant without the second one."""


def _spec(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    for spec in (cfg.get("offload") or {}).get("providers") or []:
        if isinstance(spec, dict) and str(spec.get("name", "")).strip() == name:
            return spec
    return {}


def _lockdown(cfg: dict[str, Any], name: str, provider: offload.Provider) -> tuple[bool, str]:
    if _spec(cfg, name).get("interview_command"):
        return True, "interview_command configured"
    if provider.read_only:
        return True, "read-only mode configured"
    return False, _NOT_LOCKED


def candidates(cfg: dict[str, Any]) -> list[Candidate]:
    """One entry per configured provider, saying whether it can be locked down."""
    found = []
    for name, provider in offload.providers(cfg).items():
        locked, reason = _lockdown(cfg, name, provider)
        found.append(Candidate(name=name, locked_down=locked, reason=reason))
    return found


def _with_interview_command(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """A copy of cfg in which the named provider's command is its interview_command."""
    command = _spec(cfg, name).get("interview_command")
    if not command:
        return cfg
    offload_cfg = dict(cfg.get("offload") or {})
    offload_cfg["providers"] = [
        {**spec, "command": list(command)} if isinstance(spec, dict) and spec.get("name") == name else spec
        for spec in offload_cfg.get("providers") or []
    ]
    return {**cfg, "offload": offload_cfg}


def _allow_cwd(cfg: dict, workdir: str) -> dict:
    """A copy of `cfg` whose offload roots also allow the interview's scratch folder.

    Offload refuses a working directory outside `offload.cwd_roots`, and the scratch folder
    lives in the system temp directory, so a live interview was refused outright. Only this
    one call's copy is widened, to this one empty folder.
    """
    offload_cfg = dict(cfg.get("offload") or {})
    offload_cfg["cwd_roots"] = [*(offload_cfg.get("cwd_roots") or []), workdir]
    return {**cfg, "offload": offload_cfg}


def interview(
    cfg: dict[str, Any],
    provider: str,
    *,
    approved: bool,
    extra_approved: bool = False,
    runner: Callable[..., dict[str, Any]] = offload.run,
) -> str:
    """Ask one provider the fixed question and return its raw reply.

    Raises ConsentError when `approved` is false, or when the provider cannot be
    locked down and `extra_approved` is false; RuntimeError (with the runner's reason)
    when the provider fails.
    """
    if not approved:
        raise ConsentError("an interview needs explicit approval")
    known = offload.providers(cfg)
    if provider not in known:
        raise ConsentError(f"unknown provider {provider!r}")
    locked, reason = _lockdown(cfg, provider, known[provider])
    if not locked and not extra_approved:
        raise ConsentError(f"{provider} cannot be locked down ({reason}); a second approval is required")

    workdir = tempfile.mkdtemp(prefix="faraday-learn-")
    try:
        report = runner(
            _allow_cwd(_with_interview_command(cfg, provider), workdir), provider, QUESTION, cwd=workdir, timeout_s=300.0
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if not report.get("ok"):
        raise RuntimeError(report.get("reason") or "the provider reported a failure")
    return str(report.get("stdout", ""))
