"""Delegation tools moved out of tools.py (M2).

Same names, same bodies, same behaviour as before the move.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .. import offload as offload_mod
from .tools_base import (
    _bounded,
    _fail,
    MAX_OUTPUT,
    PRIVATE_DENIED_TOOLS,
    ToolContext,
    ToolError,
    ToolPreview,
    ToolResult,
)

WRITING_TASKS = frozenset({"implement", "mechanical"})

REVIEW_FORMAT = (
    "Write each finding as a heading `### F<n> — <title> · <path>:<line> · S|M|L · read|measured`, "
    "with the path relative to this folder; follow it with a line `Quote:` and a fenced code block "
    "holding the exact cited line; a measured finding adds `Command:` and `Output:` blocks the same way; "
    "a finding without a real quote is reported as unverified."
)


def _delegate_args(args: dict[str, Any]) -> tuple[str, list[str], str | None, str | None]:
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ToolError("prompt is required and must be a non-empty string")
    if len(prompt) > 8000:
        raise ToolError(
            "prompt must be no longer than 8000 characters: describe the behaviour, the interface "
            "and the tests that prove it instead of pasting the code you want written"
        )
    need = args.get("need", [])
    allowed = {"vision", "code", "write", "tools", "local"}
    if not isinstance(need, list) or not all(
        isinstance(item, str) and item in allowed for item in need
    ):
        raise ToolError("need must be an array containing only vision, code, write, tools, local")
    provider = args.get("provider")
    if provider is not None and (not isinstance(provider, str) or not provider.strip()):
        raise ToolError("provider must be a non-empty string when supplied")
    task = args.get("task")
    if task is not None and task not in offload_mod.KNOWN_TASKS:
        raise ToolError(f"task must be one of {', '.join(offload_mod.KNOWN_TASKS)}")
    if task in WRITING_TASKS and "write" not in need:
        # Measured 2026-11-28: task="implement" without need=["write"] reached only
        # read-only providers and came back as a plan, not an implementation.
        raise ToolError(
            f'task "{task}" changes files, so also pass need=["write"] to reach a provider that can edit'
        )
    return prompt, need, provider, task


def _delegate_importance(args: dict[str, Any]) -> str:
    raw = args.get("importance")
    if raw is None:
        return "normal"
    from .. import quota_pools

    value = str(raw).strip().lower()
    if value not in quota_pools.IMPORTANCE_LEVELS:
        raise ToolError(
            f"importance must be one of {', '.join(quota_pools.IMPORTANCE_LEVELS)}"
        )
    return value


def _delegate_roster(cfg: dict[str, Any] | None) -> str:
    """Who is good and bad at what, from config, so the agent can pass `task`."""
    try:
        configured = offload_mod.providers(cfg or {})
    except (offload_mod.OffloadError, AttributeError, TypeError):
        return ""
    from .. import helper_state

    try:
        health = offload_mod.provider_health(cfg or {})
    except Exception:  # noqa: BLE001 - an unreadable record only means nobody is known to be resting
        health = {}
    lines = []
    resting = []
    for name, provider in configured.items():
        if getattr(provider, "blocked_reason", "") or provider.mode != "batch":
            continue
        if words := helper_state.rest_words(health.get(name) or {}):
            resting.append(f"{name} ({words})")
            continue
        parts = []
        if provider.strengths:
            parts.append("good at " + ", ".join(provider.strengths))
        if provider.weak_at:
            parts.append("weak at " + ", ".join(provider.weak_at))
        if parts and getattr(provider, "tier", ""):
            parts.append(f"tier={provider.tier}")
        if parts:
            lines.append(f"{name}: {'; '.join(parts)}")
    if not lines:
        return ""
    return " Pass `task` and optional `importance` so free/coding CLIs handle daily builds and frontier/expiring pools handle critical review. Providers: " + " | ".join(lines) + "." + (
        f" Not available now: {', '.join(resting)}." if resting else ""
    )


def _delegate_config(ctx: ToolContext) -> dict[str, Any]:
    workbench = ctx.cfg.get("workbench") or {}
    section = workbench.get("delegate") or {} if isinstance(workbench, dict) else {}
    return section if isinstance(section, dict) else {}


def _private_refusal(ctx: ToolContext, name: str, args: dict[str, Any]) -> str:
    if not getattr(ctx, "private", False):
        return ""
    if name in PRIVATE_DENIED_TOOLS:
        return f"{name} is not available in a private run"
    if bool(args.get("network")):
        return f"{name} with network=true is not available in a private run"
    if name in {"shell_run", "proc_start", "test_run"} and getattr(ctx, "sandbox", "off") == "off":
        # Without the sandbox a command shares the host network, so nothing stops a curl.
        return f"{name} needs the command sandbox in a private run, and the sandbox is off"
    return ""


def _delegate_task_text(ctx: ToolContext, prompt: str, task: str | None = None) -> str:
    """Apply the owner-experience-level prefix to a delegate prompt."""
    preferences = getattr(ctx, "preferences", None)
    if callable(preferences):
        preferences = preferences()
    if not isinstance(preferences, dict) or not preferences.get("experience_level"):
        store = getattr(ctx, "store", None)
        preferences = store.preferences() if callable(getattr(store, "preferences", None)) else {}
    experience_level = preferences.get("experience_level")
    if experience_level:
        text = f"Owner experience level: {experience_level}.\n\n{prompt}"
    else:
        text = prompt
    if task == "review":
        text = text + "\n\n" + REVIEW_FORMAT
    return text


def _delegate_preview(ctx: ToolContext, args: dict[str, Any]) -> ToolPreview:
    from . import delegate

    refused = _private_refusal(ctx, "delegate", args)
    if refused:
        raise ToolError(refused)
    prompt, need, provider, task = _delegate_args(args)
    importance = _delegate_importance(args)
    allowed = tuple(getattr(ctx, "seat_helpers", ()) or ())
    names = delegate.choose(
        cfg=ctx.cfg, need=need, provider=provider, task=task,
        private=getattr(ctx, "private", False), importance=importance,
        **({"allowed": allowed} if allowed else {}),
    )
    first = names[0]
    why = delegate.why(ctx.cfg, need, task, names, allowed=allowed, importance=importance)
    skill_text = delegate.skill_guidance(
        ctx.cfg,
        prompt,
        provider=first,
        allowed_providers=[first],
        private=getattr(ctx, "private", False),
    )
    is_review_state = False
    if "write" not in need:
        try:
            provider_obj = offload_mod.providers(ctx.cfg).get(first)
        except offload_mod.OffloadError:
            provider_obj = None
        if provider_obj is not None and not provider_obj.read_only:
            is_review_state = True
    base_target = f"build:{first}" if "write" in need else f"ask:{first}"
    target = f"{base_target} (review state: no edits, no shell)" if is_review_state else base_target
    warning = (
        f"WRITE-CAPABLE: may edit files in {ctx.workspace}"
        if "write" in need
        else (
            "review state: no edits, no shell"
            if is_review_state
            else "answers only; cannot change files"
        )
    )
    prompt = _delegate_task_text(ctx, prompt, task=task)
    ctx.previewed['delegate'] = base_target
    return ToolPreview(
        action="delegate",
        target=target,
        diff=(f"{prompt}\n\n{skill_text}" if skill_text else prompt)
        + f"\n{warning}"
        + (f"\n{why}" if why else ""),
        command=(first,),
        reason=(
            f"the prompt leaves this machine for {first}; if it fails it may also go to "
            f"{', '.join(names[1:3]) or 'no one else'}, but only helpers you have already allowed in this project"
        ),
    )


def _delegate_run_cfg(ctx: ToolContext) -> dict[str, Any]:
    """Permit the approved Workbench project workspace inside offload.cwd_roots.

    Keep CLI `faraday offload` strict on `offload.cwd_roots` while allowing
    Workbench `delegate()` to run inside the active project workspace (except
    protected site checkouts unless explicitly allowed in config).
    """
    from .. import config as config_mod

    offload_cfg = ctx.cfg.get("offload")
    offload_section = dict(offload_cfg) if isinstance(offload_cfg, dict) else {}
    existing = offload_section.get("cwd_roots")
    roots = list(existing) if isinstance(existing, list) else ["."]
    resolved = ctx.workspace.resolve()
    blocked_roots: list[Path] = []
    for key in ("workdir", "path", "root", "cwd"):
        raw = config_mod.get(ctx.cfg, "site", key, default=None)
        if config_mod.PUBLIC_SECTION:
            raw = raw or config_mod.get(ctx.cfg, config_mod.PUBLIC_SECTION, key, default=None)
        if isinstance(raw, str) and raw.strip():
            candidate = Path(raw).expanduser()
            base = candidate if candidate.is_absolute() else (config_mod.REPO_ROOT / candidate)
            blocked_roots.append(base.resolve())
    explicit_roots = offload_mod._cwd_roots(ctx.cfg)
    explicitly_allowed = any(
        resolved == root or resolved.is_relative_to(root) for root in explicit_roots
    )
    is_blocked = any(
        resolved == blocked or resolved.is_relative_to(blocked)
        for blocked in blocked_roots
    )
    if not explicitly_allowed and not is_blocked:
        roots.append(str(resolved))
    offload_section["cwd_roots"] = roots
    return {**ctx.cfg, "offload": offload_section}


def _citation_verdict(text: str, root: Path) -> tuple[str, dict[str, list[str]]]:
    """The citation check's verdict on a review, as lines to show and as data."""
    from .. import citations

    verified, unverified, problems = citations.check(text, root)
    if not verified and not unverified:
        line = "[citation check: no findings in the checkable format, so treat every claim as unverified]"
    else:
        line = f"[citation check: {len(verified)} of {len(verified) + len(unverified)} findings quote real code"
        line += f"; unverified: {', '.join(f'F{f.n}' for f in unverified)}]" if unverified else "]"
    lines = [line, *(f"- {problem}" for problem in problems[:10])]
    data = {
        "verified": [f"F{f.n}" for f in verified],
        "unverified": [f"F{f.n}" for f in unverified],
        "problems": problems,
    }
    return "".join(f"{entry}\n" for entry in lines), data


def _leftover_note(left: list[str]) -> str:
    from .. import helper_state

    return (
        f"Another helper {helper_state.left_words(left)[3:]}. Look at the diff first: keep what is right, "
        "finish or undo the rest."
    )


def _delegate(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from . import delegate
    from .. import helper_state

    refused = _private_refusal(ctx, "delegate", args)
    if refused:
        raise ToolError(refused)
    prompt, need, provider, task = _delegate_args(args)
    prompt = _delegate_task_text(ctx, prompt, task=task)
    importance = _delegate_importance(args)
    section = _delegate_config(ctx)
    try:
        maximum = int(section.get("max_per_run", 6))
    except (TypeError, ValueError) as exc:
        raise ToolError("workbench.delegate.max_per_run must be an integer") from exc
    if maximum < 0:
        raise ToolError("workbench.delegate.max_per_run cannot be negative")
    if ctx.delegate_count >= maximum:
        raise ToolError(f"delegate reached the per-run limit of {maximum}")

    allowed = tuple(getattr(ctx, "seat_helpers", ()) or ())
    names = delegate.choose(
        cfg=ctx.cfg, need=need, provider=provider, task=task,
        private=getattr(ctx, "private", False), importance=importance,
        **({"allowed": allowed} if allowed else {}),
    )[:3]
    why = delegate.why(ctx.cfg, need, task, names, allowed=allowed, importance=importance)
    approved = ctx.previewed.pop('delegate', '')
    if approved and names and approved != f"{'build' if 'write' in need else 'ask'}:{names[0]}":
        return ToolResult(False, error='the helper changed; ask again')
    # The approval covers the first helper. A fallback only gets the prompt when the
    # owner has already allowed that helper in this project (or listed it for unattended builds).
    names = names[:1] + [
        name for name in names[1:] if delegate.fallback_allowed(ctx.cfg, str((ctx.project or ctx.workspace).resolve()), name, "build" if "write" in need else "ask")
    ]
    object.__setattr__(ctx, "delegate_count", ctx.delegate_count + 1)
    run_cfg = _delegate_run_cfg(ctx)
    started = time.perf_counter()
    attempts: list[dict[str, Any]] = []
    left: list[str] = []
    stopped: list[str] = []
    for name in names:
        skill_text = delegate.skill_guidance(
            ctx.cfg,
            prompt,
            provider=name,
            allowed_providers=names,
            private=getattr(ctx, "private", False),
        )
        task_text = f"{prompt}\n\n{_leftover_note(left)}" if left else prompt
        outgoing = f"{task_text}\n\n{skill_text}" if skill_text else task_text
        run_kwargs: dict[str, Any] = {"cwd": str(ctx.workspace), "cancel": ctx.cancel}
        if "write" not in need:
            try:
                prov = offload_mod.providers(run_cfg).get(name)
            except offload_mod.OffloadError:
                prov = None
            if prov is not None and not prov.read_only:
                run_kwargs["state"] = "review"
        report = offload_mod.run(run_cfg, name, outgoing, **run_kwargs)
        ok = bool(report.get("ok"))
        reason = str(report.get("reason") or "").replace("\r", " ").replace("\n", " ")[:500]
        attempts.append({"provider": name, "ok": ok, "reason": reason})
        now_left = report.get("left_changed")
        if not ok and isinstance(now_left, list) and now_left:
            left = list(dict.fromkeys([*left, *(str(item) for item in now_left)]))
            stopped.append(f"{name} stopped part way and {helper_state.left_words([str(i) for i in now_left], lead='')}")
        if ok:
            full_stdout = str(report.get("stdout") or "")
            output, truncated = _bounded(full_stdout, MAX_OUTPUT)
            before = "".join(f"[{line}; check those too]\n" for line in stopped)
            duration_ms = int((time.perf_counter() - started) * 1000)
            data: dict[str, Any] = {
                "provider": name,
                "importance": importance,
                "usage": report.get("usage"),
                "attempts": attempts,
                "duration_ms": duration_ms,
            }
            if why:
                data["why"] = why
            verdict = ""
            if task == "review":
                verdict, data["citations"] = _citation_verdict(full_stdout, ctx.workspace)
            # The verdict goes before the helper's text, so a verdict the helper printed itself comes second.
            output = f"{before}[answered by {name}]\n{verdict}{output}"
            return ToolResult(
                True,
                output=output,
                duration_ms=duration_ms,
                truncated=truncated,
                data=data,
            )

    duration_ms = int((time.perf_counter() - started) * 1000)
    details = "\n".join(
        f"{attempt['provider']}: {attempt['reason'] or 'failed'}" for attempt in attempts
    )
    details += "".join(f"\n{line}" for line in stopped if line.split(" and ", 1)[1] not in details)
    advice = "look at `git diff` first: keep what is right, then do it yourself" if left else "do it yourself"
    failure = _fail(f"all delegation providers failed:\n{details}\nDo not delegate this again; {advice}.")
    return ToolResult(False, error=failure.error, duration_ms=duration_ms)