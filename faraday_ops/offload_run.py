"""Single-provider, chain, retry and file-watching execution for offload."""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import active_agents, helper_state, quota_pools, watchlog
from .offload_brief import (
    _brief_keep,
    _discard_brief,
    _paste_rules,
    _validate_prompt,
    brief_text,
    paste_text,
    write_brief,
)
from .offload_config import (
    BRIEF_TOKEN,
    INSTRUCTION_TOKEN,
    PROMPT_TOKEN,
    STRATEGIES,
    OffloadError,
    Provider,
    _log_dir,
    _offload_cfg,
    enabled,
    providers,
)
from .offload_env import missing_env, read_secrets, resolve_cwd, secrets_path
from .offload_exec import _run_batch_streaming, _run_tty
from .offload_plan import apply_policy, child_env, plan, resolve_chain
from .offload_proc import (
    STDOUT_HEAD,
    _absorb_usage_file,
    _complete_batch,
    _empty_result,
    _is_transient,
    _kill,
    _truncate,
    _tty_prompt,
    _write_transcript,
)
from .offload_report import _finish_watch, _share_connectors, _start_watch, _watch_sink, usage
from .offload_state import _auth_failure_line, record_outcome

TRANSIENT_BACKOFF_S = (5.0, 15.0)
# Which attempt of one logical run is being logged: a retry is a new transcript but not a new run
# against the daily cap (one brief costs one run however many network blips it survived).
_ATTEMPT: contextvars.ContextVar[int] = contextvars.ContextVar("offload_attempt", default=1)
TRANSIENT_NOTE = (
    "\n\nNote: the previous attempt of this task stopped on a network error partway. The "
    "working tree may already hold part of the work. Check its current state first and do not "
    "redo what is finished."
)
LOCAL_FAMILY = "local"


def _offload_mod() -> Any:
    return sys.modules.get("faraday_ops.offload")


def run_chain(
    cfg: dict[str, Any],
    prompt: str,
    *,
    chain: Sequence[str] | None = None,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Try each configured free agent in order and stop at the first that completes.

    A missing binary is skipped, a failed or timed-out run falls through, and a
    reached daily cap stops the walk (retrying cannot help until tomorrow).
    """
    facade = _offload_mod()
    providers_fn = getattr(facade, "providers", providers)
    run_fn = getattr(facade, "run", run)
    shutil_mod = getattr(facade, "shutil", shutil)

    report: dict[str, Any] = {
        "ok": False,
        "provider": "auto",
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
        "attempts": [],
        "policy": {},
    }
    if not enabled(cfg):
        report["reason"] = "offload_disabled"
        return report
    try:
        names = resolve_chain(cfg, chain)
        resolve_cwd(cfg, cwd)
    except OffloadError as exc:
        report["reason"] = str(exc)
        return report
    if not (prompt or "").strip():
        report["reason"] = "an offload needs a prompt"
        return report

    known = providers_fn(cfg)
    names, notes = apply_policy(cfg, names, log_dir=log_dir, now=now)
    report["policy"] = notes
    attempts: list[dict[str, Any]] = report["attempts"]
    last: dict[str, Any] | None = None
    for name in names:
        if notes.get(name, "").startswith("needs sign-in"):
            attempts.append(
                {"provider": name, "ok": False, "skipped": notes[name]}
            )
            continue
        provider = known[name]
        if shutil_mod.which(provider.binary) is None:
            attempts.append({"provider": name, "ok": False, "skipped": "not installed"})
            continue
        if dry_run:
            # The argv is what the first installed provider would run; the rest are
            # only fallbacks, and printing four argvs hides the one that matters.
            outcome = run_fn(
                cfg,
                name,
                prompt,
                cwd=cwd,
                timeout_s=timeout_s,
                dry_run=True,
                log_dir=log_dir,
                env=env,
                now=now,
            )
            attempts.append({"provider": name, "ok": outcome["ok"], "reason": "dry_run"})
            outcome["attempts"] = attempts
            return outcome
        outcome = run_fn(
            cfg,
            name,
            prompt,
            cwd=cwd,
            timeout_s=timeout_s,
            log_dir=log_dir,
            env=env,
            now=now,
        )
        report["ran"] = report["ran"] or outcome["ran"]
        attempts.append(
            {
                "provider": name,
                "ok": outcome["ok"],
                "blocked": outcome.get("blocked", False),
                "reason": outcome["reason"],
                "exit_code": outcome["exit_code"],
                "duration_ms": outcome["duration_ms"],
                "transcript": outcome.get("transcript"),
            }
        )
        if outcome["ok"]:
            outcome["attempts"] = attempts
            return outcome
        last = outcome
        # Do not stop at a spent cap: a later entry may be local and uncapped, and
        # a capped provider refuses in milliseconds without spawning anything.

    if last is not None:
        for key in (
            "stdout",
            "stderr",
            "transcript",
            "truncated",
            "requires_verification",
            "prompt_sha256",
        ):
            report[key] = last[key]
    if attempts:
        report["reason"] = "no provider completed: " + "; ".join(
            f"{entry['provider']} {entry.get('reason') or entry.get('skipped') or 'failed'}"
            for entry in attempts
        )
    else:
        report["reason"] = "no provider is installed; run offload --install-missing"
    return report


def sensitive_values(
    cfg: dict[str, Any], prompt: str = "", env: dict[str, str] | None = None
) -> list[str]:
    """The values no offload artifact may contain: prompt, secrets and key env vars.

    The watch log imports this list rather than keeping a second, drifting copy.
    """
    sensitive = [prompt, *read_secrets(cfg).values()]
    source_env = env if env is not None else os.environ
    sensitive.extend(
        value
        for key, value in source_env.items()
        if re.search(r"(?:KEY|TOKEN|SECRET|PASSWORD|AUTH|CREDENTIAL)", key, re.IGNORECASE)
    )
    return [str(value) for value in sensitive if value]


def _log_result(
    cfg: dict[str, Any],
    result: dict[str, Any],
    prompt: str,
    log_dir: str | os.PathLike[str] | None,
    env: dict[str, str] | None = None,
) -> None:
    """Write the transcript. A failure to log is reported, never swallowed."""
    sens_fn = getattr(_offload_mod(), "sensitive_values", sensitive_values)
    if not result.get("ok"):
        auth_result = dict(result)
        for key in ("stdout", "stderr"):
            auth_result[key] = str(auth_result.get(key) or "").replace(prompt, "[redacted]")
        sensitive = sens_fn(cfg, prompt, env)
        auth_line = _auth_failure_line(auth_result, sensitive)
        if auth_line is not None:
            result["reason"] = f"needs sign-in: {auth_line}"
    store_prompt = bool(_offload_cfg(cfg).get("store_prompt", False))
    try:
        transcript = _write_transcript(
            _log_dir(cfg, log_dir),
            {
                **{key: value for key, value in result.items() if key != "transcript"},
                **({"attempt": _ATTEMPT.get()} if _ATTEMPT.get() > 1 else {}),
            },
            prompt,
            store_prompt=store_prompt,
        )
        result["transcript"] = str(transcript)
    except OSError as exc:
        result["log_error"] = str(exc)
    record_outcome(cfg, result, log_dir=log_dir)
    if result.get("ok") or result.get("usage"):
        quota_pools.record_cli_usage(
            cfg,
            str(result.get("provider") or ""),
            usage=result.get("usage") if isinstance(result.get("usage"), dict) else None,
            ok=bool(result.get("ok")),
            log_dir=_log_dir(cfg, log_dir),
        )


def _local_provider(cfg: dict[str, Any], name: str) -> Provider | None:
    """The provider when it runs on this machine's GPU (`family: local` or `local_gpu: true`)."""
    providers_fn = getattr(_offload_mod(), "providers", providers)
    try:
        provider = providers_fn(cfg).get(name)
    except OffloadError:
        return None
    if provider is None:
        return None
    if str(provider.family or "").lower() != LOCAL_FAMILY and not provider.local_gpu:
        return None
    return provider


def run(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    *,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
    cancel: threading.Event | None = None,
    on_delta: Callable[[str], None] | None = None,
    state: str | None = None,
) -> dict[str, Any]:
    """Run one offload. Never raises for a failed provider; returns a report.

    A local-family provider (an Ollama model on this card) runs under the GPU
    lease: it is refused while an interactive session or another job holds it,
    and its wall time is recorded against the GPU budget.
    """
    providers_fn = getattr(_offload_mod(), "providers", providers)
    if state not in (None, "review"):
        refused = _empty_result(name)
        refused["reason"] = f"unknown state {state!r}"
        refused["error"] = refused["reason"]
        return refused
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "timeout_s": timeout_s,
        "dry_run": dry_run,
        "log_dir": log_dir,
        "env": env,
        "now": now,
        "cancel": cancel,
        "on_delta": on_delta,
        "state": state,
    }
    barred = providers_fn(cfg).get(name)
    if barred is not None and barred.blocked_reason:
        refused = _empty_result(name)
        refused["reason"] = f"blocked: {barred.blocked_reason}"
        return refused
    local = None if dry_run or not enabled(cfg) else _local_provider(cfg, name)
    if local is None:
        return _run_watching_files(cfg, name, prompt, kwargs, barred)
    from . import gpu as gpu_mod

    limit = max(1.0, float(timeout_s or local.timeout_s))
    try:
        with gpu_mod.local_model_lease(cfg, f"offload:{name}", ttl_s=limit + 120.0):
            return _run_watching_files(cfg, name, prompt, kwargs, barred)
    except gpu_mod.GpuRefused as exc:
        refused = _empty_result(name)
        refused["reason"] = f"gpu lease: {exc}"
        refused["blocked"] = True
        return refused


def _apply_review_verdict(result: dict[str, Any], changed: list[str] | None, guard: str) -> dict[str, Any]:
    result["state"] = "review"
    result["guard"] = guard
    if changed is None:
        msg = "could not check that the reviewer left the folder unchanged (not a git work tree)"
        result["ok"] = False
        result["error"] = msg
        result["reason"] = msg
        result["stdout"] = ""
    elif changed:
        msg = "the reviewer changed files: " + ", ".join(changed[:10])
        result["ok"] = False
        result["error"] = msg
        result["reason"] = msg
        result["stdout"] = ""
        result["review_changed"] = list(changed)
    return result


def _run_watching_files(
    cfg: dict[str, Any], name: str, prompt: str, kwargs: dict[str, Any], provider: Any
) -> dict[str, Any]:
    """A run that, when a helper that may write fails, names the files it left changed."""
    state = kwargs.get("state")
    if (
        state == "review"
        and provider is not None
        and not provider.read_only
        and not kwargs.get("dry_run")
        and enabled(cfg)
    ):
        if provider.review is None:
            return _run_one_retrying(cfg, name, prompt, **kwargs)
        from . import offload_review

        guard = provider.review.guard
        try:
            real_folder = resolve_cwd(cfg, kwargs.get("cwd"))
        except OffloadError as exc:
            refused = _empty_result(name)
            refused["reason"] = str(exc)
            refused["error"] = str(exc)
            return refused
        if guard == "copy":
            with offload_review.copied_workspace(real_folder) as copy_path:
                before_tree = helper_state.Tree(copy_path)
                copy_kwargs = {**kwargs, "cwd": str(copy_path), "_trusted_cwd": copy_path}
                result = _run_one_retrying(cfg, name, prompt, **copy_kwargs)
                changed = before_tree.changed()
        else:
            before_tree = helper_state.Tree(real_folder)
            result = _run_one_retrying(cfg, name, prompt, **kwargs)
            changed = before_tree.changed()
        return _apply_review_verdict(result, changed, guard)

    before = None
    if provider is not None and not provider.read_only and not kwargs.get("dry_run") and enabled(cfg):
        with contextlib.suppress(OffloadError):
            before = helper_state.Tree(resolve_cwd(cfg, kwargs.get("cwd")))
    result = _run_one_retrying(cfg, name, prompt, **kwargs)
    if before is not None and result.get("ran") and not result.get("ok"):
        left = before.changed()
        if left is not None:
            result["left_changed"] = left
            if left:
                result["reason"] = f"{result.get('reason') or 'failed'}. {helper_state.left_words(left)}"
    return result


def _prompt_limit(cfg: dict[str, Any], name: str) -> int | None:
    providers_fn = getattr(_offload_mod(), "providers", providers)
    try:
        provider = providers_fn(cfg).get(name.strip().lower()) or providers_fn(cfg).get(name)
    except OffloadError:
        return None
    return provider.max_prompt_chars if provider is not None else None


def _run_one_retrying(
    cfg: dict[str, Any], name: str, prompt: str, **kwargs: Any
) -> dict[str, Any]:
    """`_run_one`, retried on a transient network failure with a note about partial work."""
    backoff = getattr(_offload_mod(), "TRANSIENT_BACKOFF_S", TRANSIENT_BACKOFF_S)
    holder: list[watchlog.WatchLog] = []
    watcher: watchlog.WatchLog | None = None
    result: dict[str, Any] = {}
    try:
        result = _run_one(
            cfg, name, prompt, **kwargs, _watcher=None, _watch_holder=holder, _final=False
        )
        watcher = holder[0] if holder else None
        retries = 0
        for pause in backoff:
            cancel = kwargs.get("cancel")
            if kwargs.get("dry_run") or not _is_transient(result) or (cancel is not None and cancel.is_set()):
                break
            limit = _prompt_limit(cfg, name)
            if limit is not None and len(prompt) + len(TRANSIENT_NOTE) > limit:
                break  # the note would turn a network blip into a prompt-too-long refusal
            time.sleep(pause)
            retries += 1
            if watcher is not None:
                with contextlib.suppress(Exception):
                    watcher.retry(retries + 1)
            token = _ATTEMPT.set(retries + 1)
            try:
                result = _run_one(
                    cfg,
                    name,
                    prompt + TRANSIENT_NOTE,
                    **kwargs,
                    _watcher=watcher,
                    _final=False,
                )
            finally:
                _ATTEMPT.reset(token)
        if retries:
            result["retries"] = retries
        return result
    finally:
        _finish_watch(watcher, result)


def _run_one(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    *,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
    cancel: threading.Event | None = None,
    on_delta: Callable[[str], None] | None = None,
    state: str | None = None,
    _trusted_cwd: Path | None = None,
    _watcher: watchlog.WatchLog | None = None,
    _watch_holder: list[watchlog.WatchLog] | None = None,
    _final: bool = True,
) -> dict[str, Any]:
    """One offload without the GPU lease; `run` adds it for local models.

    `cancel` is for a read-only loser in a fan-out: the wait is polled so another
    thread can stop it once a peer answers. It is ignored for a provider that
    could edit, because killing a half-written edit is worse than waiting.
    """
    from .offload_parallel import run_parallel

    facade = _offload_mod()
    providers_fn = getattr(facade, "providers", providers)
    plan_fn = getattr(facade, "plan", plan)
    chain_fn = getattr(facade, "run_chain", run_chain)
    parallel_fn = getattr(facade, "run_parallel", run_parallel)
    kill_fn = getattr(facade, "_kill", _kill)
    subproc_mod = getattr(facade, "subprocess", subprocess)

    watcher = _watcher
    lowered = name.strip().lower()
    if lowered in ("auto", "chain"):
        return chain_fn(
            cfg,
            prompt,
            cwd=cwd,
            timeout_s=timeout_s,
            dry_run=dry_run,
            log_dir=log_dir,
            env=env,
            now=now,
        )
    if lowered in ("parallel", "fanout", "race", "gather"):
        return parallel_fn(
            cfg,
            prompt,
            strategy=lowered if lowered in STRATEGIES else None,
            cwd=cwd,
            timeout_s=timeout_s,
            dry_run=dry_run,
            log_dir=log_dir,
            env=env,
            now=now,
        )
    result: dict[str, Any] = _empty_result(name)
    if not enabled(cfg):
        result["reason"] = "offload_disabled"
        return result

    try:
        provider = providers_fn(cfg)[name]
        if state not in (None, "review"):
            raise OffloadError(f"unknown state {state!r}")
        if state == "review" and not provider.read_only:
            from . import offload_review

            provider = offload_review.review_provider(provider)
        workdir = _trusted_cwd if _trusted_cwd is not None else resolve_cwd(cfg, cwd)
        text = _validate_prompt(provider, prompt)
    except (OffloadError, KeyError) as exc:
        result["reason"] = str(exc)
        return result

    if provider.blocked_reason:
        result["reason"] = f"blocked: {provider.blocked_reason}"
        return result

    result["prompt_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    result["requires_verification"] = provider.produces_code
    result["handoff"] = provider.handoff

    if dry_run:
        try:
            result["argv"] = plan_fn(cfg, name, text, cwd=str(workdir), state=state)
        except OffloadError as exc:
            result["reason"] = str(exc)
            return result
        result["ok"] = True
        result["reason"] = "dry_run: argv built, nothing executed"
        return result

    missing = missing_env(provider, read_secrets(cfg), env)
    if missing:
        # Cheap and decisive: a provider without its key cannot answer, and finding
        # that out by spawning it costs a slot and a timeout.
        result["reason"] = (
            f"missing_env: {', '.join(missing)} - add it to {secrets_path(cfg)}"
        )
        return result

    limit = max(1.0, float(timeout_s or provider.timeout_s))
    spend = usage(cfg, log_dir=log_dir, now=now)
    if (
        provider.counts_against_cap
        and spend["daily_cap"]
        and spend["runs"] >= spend["daily_cap"]
    ):
        result["reason"] = (
            f"daily_cap_reached: {spend['runs']} of {spend['daily_cap']} runs used today"
        )
        return result

    share_note = _share_connectors(cfg, name, provider, workdir)
    if share_note:
        result["connectors_note"] = share_note

    marker = (
        f"{provider.done_marker}_{uuid4().hex[:6]}"
        if provider.mode == "tty" and provider.done_marker
        else ""
    )
    # Written only when something will actually read it: a `{prompt}` command or a
    # paste-mode TUI must not leave a stray brief behind.
    wants_brief = (
        provider.mode == "tty" and provider.handoff == "brief"
    ) or any(
        token in part for part in provider.command for token in (BRIEF_TOKEN, INSTRUCTION_TOKEN)
    )
    brief_body = ""
    brief_path: Path | None = None
    if wants_brief:
        brief_body = brief_text(text, workdir=workdir, marker=marker)
        try:
            brief_path = write_brief(cfg, brief_body, workdir=workdir)
        except OSError as exc:
            result["reason"] = f"cannot write the brief: {exc}"
            return result
        result["brief_kept"] = _brief_keep(cfg)
        result["brief"] = str(brief_path) if _brief_keep(cfg) else None
    sent = text
    if provider.mode == "batch" and not wants_brief and _paste_rules(cfg):
        candidate = paste_text(text)
        if len(candidate) <= provider.max_prompt_chars:
            sent = candidate
            brief_body = sent
        else:
            result["paste_rules"] = "left out: with the rules the task is over the helper's prompt cap"
    try:
        argv = plan_fn(cfg, name, sent, cwd=str(workdir), brief=brief_path, state=state)
    except OffloadError as exc:
        result["reason"] = str(exc)
        _discard_brief(cfg, brief_path)
        return result
    result["argv"] = [part.replace(sent, PROMPT_TOKEN) for part in argv]
    usage_file: Path | None = None
    run_argv = list(argv)
    if provider.mode == "batch" and provider.usage_file_flag and not dry_run:
        fd, raw_usage_path = tempfile.mkstemp(prefix="faraday-usage-", suffix=".json")
        os.close(fd)
        usage_file = Path(raw_usage_path)
        run_argv.extend([provider.usage_file_flag, str(usage_file)])
    if watcher is None:
        watcher = _start_watch(cfg, name, text, log_dir, env)
        if watcher is not None and _watch_holder is not None:
            _watch_holder.append(watcher)
    watch_path = str(watcher.path) if watcher is not None else None
    watch_title = watcher.title if watcher is not None else ""

    try:
        with active_agents.tracking(
            lowered, watch_log=watch_path, title=watch_title
        ):
            if provider.mode == "tty":
                try:
                    outcome = _run_tty(
                        provider,
                        run_argv,
                        _tty_prompt(text, marker, brief_path),
                        workdir,
                        child_env(cfg, provider, env),
                        limit,
                        marker,
                        brief_body,
                        cancel=cancel,
                        on_clean=_watch_sink(watcher),
                    )
                except OffloadError as exc:
                    result["reason"] = str(exc)
                    _finish_watch(watcher, result, _final)
                    _discard_brief(cfg, brief_path)
                    return result
                result.update(outcome)
                _finish_watch(watcher, result, _final)
                _log_result(cfg, result, text, log_dir, env)
                _discard_brief(cfg, brief_path)
                return result

            if provider.mode == "batch" and (
                on_delta is not None or watcher is not None or provider.give_up_on
            ):
                watch_stdout = _watch_sink(watcher)

                def deliver_stdout(text: str) -> None:
                    if watch_stdout is not None:
                        watch_stdout(text)
                    if on_delta is not None:
                        with contextlib.suppress(Exception):
                            on_delta(text)

                outcome = _run_batch_streaming(
                    provider,
                    run_argv,
                    workdir,
                    child_env(cfg, provider, env),
                    limit,
                    deliver_stdout,
                    cancel=cancel,
                    brief_body=brief_body,
                    on_stderr=_watch_sink(watcher, stream="stderr"),
                )
                result.update(outcome)
                _absorb_usage_file(result, usage_file)
                usage_file = None
                # The streaming branch builds the same completion report; keep the
                # caller's verification contract and log the final bytes, not chunks.
                result["stdout"] = _truncate(
                    str(outcome.get("stdout") or ""), STDOUT_HEAD, keep="head"
                )[0]
                _finish_watch(watcher, result, _final)
                _log_result(cfg, result, text, log_dir, env)
                _discard_brief(cfg, brief_path)
                return result

            started = time.perf_counter()
            try:
                process = subproc_mod.Popen(
                    run_argv,
                    cwd=str(workdir),
                    env=child_env(cfg, provider, env),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=os.name != "nt",
                )
            except OSError as exc:
                result["reason"] = f"could not start {provider.binary}: {exc}"
                result["duration_ms"] = int((time.perf_counter() - started) * 1000)
                _finish_watch(watcher, result, _final)
                _discard_brief(cfg, brief_path)
                return result

            timed_out = False
            cancelled = False
            try:
                if cancel is None:
                    try:
                        stdout, stderr = process.communicate(timeout=limit)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        kill_fn(process)
                        stdout, stderr = process.communicate()
                else:
                    # Polled, not blocked: a read-only loser must be stoppable the moment a
                    # peer answers. The provider cannot have written anything, so the kill
                    # cannot leave a half-applied edit behind.
                    deadline = started + limit
                    while True:
                        if cancel.is_set():
                            cancelled = True
                            kill_fn(process)
                            stdout, stderr = process.communicate()
                            break
                        remaining = deadline - time.perf_counter()
                        if remaining <= 0:
                            timed_out = True
                            kill_fn(process)
                            stdout, stderr = process.communicate()
                            break
                        try:
                            stdout, stderr = process.communicate(timeout=min(0.25, remaining))
                            break
                        except subprocess.TimeoutExpired:
                            continue
            except BaseException:  # we are being stopped: a helper must not go on writing with nobody to report it
                kill_fn(process)
                raise
            duration_ms = int((time.perf_counter() - started) * 1000)
            result = _complete_batch(
                result,
                provider,
                stdout or "",
                stderr or "",
                exit_code=process.returncode,
                duration_ms=duration_ms,
                limit=limit,
                timed_out=timed_out,
                cancelled=cancelled,
                brief_body=brief_body,
            )
            _absorb_usage_file(result, usage_file)
            usage_file = None
            _finish_watch(watcher, result, _final)
            _log_result(cfg, result, text, log_dir, env)
            _discard_brief(cfg, brief_path)
            return result
    finally:
        if usage_file is not None:
            with contextlib.suppress(OSError):
                usage_file.unlink()
