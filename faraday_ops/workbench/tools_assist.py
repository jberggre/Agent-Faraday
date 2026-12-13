"""Assistant, skill, quick-help and image-generation tools for the workbench."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from typing import Any

from .. import offload as offload_mod
from .tools_base import ToolContext, ToolError, ToolPreview, ToolResult, _fail
from .tools_delegate import _private_refusal


def _tools_mod() -> Any:
    return sys.modules.get(f"{__package__}.tools")


def _skill_load(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from .. import skills as skills_mod

    name = str(args.get("name") or "").strip()
    found = skills_mod.find(ctx.cfg, name) if name else None
    if found is None:
        return _fail(f"no skill named {name!r}")
    return ToolResult(True, output=found.body, data={"skill": found.name, "path": str(found.path)})


def _agent_spawn(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from . import agentdefs

    prompts = args.get("prompts")
    single = str(args.get("prompt") or "").strip()
    if prompts is None:
        prompts = [single] if single else []
    if not isinstance(prompts, list) or not prompts or not all(isinstance(p, str) and p.strip() for p in prompts):
        return _fail("prompt (or a non-empty prompts list of strings) is required")
    if len(prompts) > 6:
        return _fail("at most 6 prompts per call")
    if ctx.spawn is None:
        return _fail("sub-agents are not available in this run")
    definition = None
    name = str(args.get("agent") or "").strip()
    if name:
        defs, _ = agentdefs.load_defs(ctx.workspace)
        definition = defs.get(name)
        if definition is None:
            known = ", ".join(sorted(defs)) or "none defined"
            return _fail(f"unknown sub-agent {name!r}; known: {known}")
    answers = []
    for index, prompt in enumerate(prompts, 1):
        try:
            answer = ctx.spawn(prompt.strip(), definition) if definition else ctx.spawn(prompt.strip())
        except Exception as exc:  # noqa: BLE001 - a failed sub-agent is reported to its parent
            answer = f"sub-agent failed: {type(exc).__name__}: {exc}"
        answers.append(answer)
    if len(answers) == 1:
        return ToolResult(True, output=answers[0])
    return ToolResult(True, output="\n\n".join(f"[{i}] {a}" for i, a in enumerate(answers, 1)))


def _quick_help_args(args: dict[str, Any]) -> tuple[str, str]:
    """Validate and extract question + kind from quick-help args."""
    from . import quick_help as qh_mod

    question = args.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ToolError("question must be a non-empty string")
    if len(question) > 4000:
        raise ToolError(f"question is too long ({len(question)} characters); max 4000")

    kind = args.get("kind")
    if kind not in qh_mod.KINDS:
        raise ToolError(
            f"kind must be one of {qh_mod.KINDS}; got {kind!r}"
        )
    return question, kind


def _quick_help(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Run a quick-help request through the plan-and-try loop."""
    from . import consent as consent_mod
    from . import quick_help as qh_mod

    question, kind = _quick_help_args(args)

    # Private-refusal check first
    refused = _private_refusal(ctx, "quick_help", args)
    if refused:
        raise ToolError(refused)

    names, skipped = qh_mod.plan(ctx.cfg, kind)
    if not names:
        parts = "; ".join(f"{n}: {r}" for n, r in skipped)
        raise ToolError(
            f"no quick-help helper is ready; skipped: {parts}"
        )

    approved = ctx.previewed.pop('quick_help', '')
    if approved and names and approved != f'ask:{names[0]}':
        return ToolResult(False, error='the helper changed; ask again')

    # Filter by consent (same pattern as _delegate)
    workspace_key = str((ctx.project or ctx.workspace).resolve())
    names = names[:1] + [
        name for name in names[1:]
        if consent_mod.granted(ctx.cfg, workspace_key, name)
    ]

    # Create a temporary folder for this run
    folder = tempfile.mkdtemp(prefix="faraday-quickhelp-")
    timeout_s = qh_mod.timeout_s(ctx.cfg)

    facade = _tools_mod()
    offload = getattr(facade, "offload_mod", offload_mod)
    shutil_mod = getattr(facade, "shutil", shutil)

    started = time.perf_counter()
    attempts: list[dict[str, Any]] = []
    try:
        run_cfg = {
            **ctx.cfg,
            "offload": {
                **(ctx.cfg.get("offload") or {}),
                "cwd_roots": [folder],
            },
        }
        for name in names:
            report = offload.run(
                run_cfg, name, question,
                cwd=folder,
                timeout_s=timeout_s,
                cancel=ctx.cancel,
            )
            ok = bool(report.get("ok"))
            reason = str(report.get("reason") or "failed")
            attempts.append({"provider": name, "ok": ok, "reason": reason})
            if ok:
                secs = max(1, int(time.perf_counter() - started))
                output = str(report.get("stdout") or "")
                return ToolResult(
                    True,
                    output=f"[answered by {name} ({kind}) in {secs} s]\n{output}",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    data={
                        "provider": name,
                        "kind": kind,
                        "usage": report.get("usage"),
                        "attempts": attempts,
                        "duration_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
    finally:
        shutil_mod.rmtree(folder, ignore_errors=True)

    # All failed
    details = "\n".join(f"{a['provider']}: {a['reason']}" for a in attempts)
    return ToolResult(
        False,
        error=f"all quick-help helpers failed:\n{details}",
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def _quick_help_preview(ctx: ToolContext, args: dict[str, Any]) -> ToolPreview:
    """Build a preview for quick_help showing which helper will be asked."""
    from . import quick_help as qh_mod

    question, kind = _quick_help_args(args)

    # Private-refusal check first (same order as _quick_help)
    refused = _private_refusal(ctx, "quick_help", args)
    if refused:
        raise ToolError(refused)

    names, skipped = qh_mod.plan(ctx.cfg, kind)
    if not names:
        parts = "; ".join(f"{n}: {r}" for n, r in skipped)
        raise ToolError(
            f"no quick-help helper is ready; skipped: {parts}"
        )

    first = names[0]
    others = names[1:3]
    ctx.previewed['quick_help'] = f'ask:{first}'
    return ToolPreview(
        action="delegate",
        target=f"ask:{first}",
        diff=question[:4000] + "\nanswers only; cannot change files",
        command=(first,),
        reason=(
            f"the question leaves this machine for {first}; if it fails it may also go to "
            f"{', '.join(others) or 'no one else'}, but only helpers you have already allowed in this project"
        ),
    )


def _image_generate_args(args: dict[str, Any]) -> tuple[str, str]:
    """Validate and extract prompt + size from image_generate args."""
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ToolError("prompt must be a non-empty string")
    if len(prompt) > 4000:
        raise ToolError(f"prompt is too long ({len(prompt)} characters); max 4000")

    size = args.get("size", "1024x1024")
    valid_sizes = ("1024x1024", "1536x1024", "1024x1536")
    if size not in valid_sizes:
        raise ToolError(
            f"size must be one of {valid_sizes}; got {size!r}"
        )
    return prompt, size


def _image_generate(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Generate an image using the configured image provider order."""
    from . import consent as consent_mod
    from . import images as img_mod

    prompt, size = _image_generate_args(args)

    # Private-refusal check first
    refused = _private_refusal(ctx, "image_generate", args)
    if refused:
        raise ToolError(refused)

    # In a private run, only providers marked private_ok are usable.
    if getattr(ctx, "private", False):
        names, skipped = img_mod.plan(ctx.cfg, private=True)
        if not names:
            parts = "; ".join(f"{n}: {r}" for n, r in skipped)
            raise ToolError(
                f"no image provider is ready in a private run; skipped: {parts}"
            )
    else:
        names, skipped = img_mod.plan(ctx.cfg)
        if not names:
            parts = "; ".join(f"{n}: {r}" for n, r in skipped)
            raise ToolError(
                f"no image provider is ready; skipped: {parts}"
            )

    approved = ctx.previewed.pop('image_generate', '')
    if approved and names and approved != f'image:{names[0]}':
        return ToolResult(False, error='the provider changed; ask again')

    # Filter by consent (same pattern as _delegate / _quick_help)
    workspace_key = str((ctx.project or ctx.workspace).resolve())
    names = names[:1] + [
        name for name in names[1:]
        if consent_mod.granted(ctx.cfg, workspace_key, name, 'image')
    ]

    started = time.perf_counter()
    attempts: list[dict[str, Any]] = []
    last_error = ""
    for name in names:
        try:
            raw = img_mod.generate(
                prompt,
                provider_name=name,
                cfg=ctx.cfg,
                size=size,
            )
            # Write the image into <project>/images/ or <workspace>/images/
            target_dir = (ctx.project or ctx.workspace) / "images"
            target_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%dT%H%M%S")
            fname = f"image_{stamp}_{os.urandom(4).hex()}.png"
            target_path = target_dir / fname
            target_path.write_bytes(raw)
            duration_ms = int((time.perf_counter() - started) * 1000)
            base = ctx.project or ctx.workspace
            return ToolResult(
                True,
                output=f"Image saved to images/{fname} (provider: {name})",
                duration_ms=duration_ms,
                data={
                    "provider": name,
                    "size": size,
                    "path": str(target_path.relative_to(base)),
                    "attempts": attempts,
                    "duration_ms": duration_ms,
                },
            )
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)[:500]
            attempts.append({"provider": name, "ok": False, "reason": last_error})

    details = "\n".join(f"{a['provider']}: {a['reason']}" for a in attempts)
    return ToolResult(
        False,
        error=f"all image providers failed:\n{details}",
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def _image_generate_preview(ctx: ToolContext, args: dict[str, Any]) -> ToolPreview:
    """Build a preview for image_generate showing which provider will be asked."""
    from . import images as img_mod

    prompt, size = _image_generate_args(args)

    # Private-refusal check first (same order as _image_generate)
    refused = _private_refusal(ctx, "image_generate", args)
    if refused:
        raise ToolError(refused)

    # In a private run, only providers marked private_ok are usable.
    if getattr(ctx, "private", False):
        names, skipped = img_mod.plan(ctx.cfg, private=True)
        if not names:
            parts = "; ".join(f"{n}: {r}" for n, r in skipped)
            raise ToolError(
                f"no image provider is ready in a private run; skipped: {parts}"
            )
    else:
        names, skipped = img_mod.plan(ctx.cfg)
        if not names:
            parts = "; ".join(f"{n}: {r}" for n, r in skipped)
            raise ToolError(
                f"no image provider is ready; skipped: {parts}"
            )

    first = names[0]
    others = names[1:3]
    ctx.previewed['image_generate'] = f'image:{first}'
    return ToolPreview(
        action="network",
        target=f"image:{first}",
        diff=prompt[:4000] + f"\nsize: {size}",
        command=(first,),
        reason=(
            f"the prompt leaves this machine for {first}; if it fails it may also go to "
            f"{', '.join(others) or 'no one else'}, but only helpers you have already allowed in this project"
        ),
    )
