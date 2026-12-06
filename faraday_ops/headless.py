"""One workbench agent run without the console: `faraday run`.

`faraday repl --print` is a single provider turn with no tools. This is the real
loop (tools, sandbox, approvals, GPU and budget gates) driven to completion and
reported as text, one JSON object, or a JSONL event stream.

Exit codes: 0 the run succeeded; 1 it failed; 2 it was refused before doing any
work (empty prompt, bad workspace, no sandbox for auto-approval, a gate refusal);
3 it was cancelled or timed out.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from . import paths
from .workbench import driver
from .workbench import sandbox as sandbox_mod
from .workbench.errors import WorkbenchError
from .workbench.events import EventBus
from .workbench.runtime import AgentRuntime, RunRequest
from .workbench.store import WorkbenchStore
from .workbench.workspaces import WorkspaceError, WorkspaceService

FORMATS = ("text", "json", "jsonl")
APPROVALS = ("none", "sandboxed", "readonly")


def _refuse(message: str, out: TextIO, fmt: str) -> int:
    if fmt == "text":
        print(f"[faraday] {message}", file=sys.stderr)
    else:
        print(json.dumps({"ok": False, "status": "refused", "reason": message}), file=out)
    return 2


def run_headless(
    cfg: dict[str, Any],
    prompt: str,
    workspace: str,
    *,
    agent: str = "builder",
    mode: str = "build",
    approve: str = "sandboxed",
    fmt: str = "text",
    timeout_s: float = 1800.0,
    until: str = "",
    out: TextIO | None = None,
    model_factory: Any = None,
    store_path: Any = None,
    **runtime_kwargs: Any,
) -> int:
    out = out or sys.stdout
    if fmt not in FORMATS or approve not in APPROVALS:
        return _refuse(f"format must be one of {FORMATS} and approve one of {APPROVALS}", out, "text")
    if not (prompt or "").strip():
        return _refuse("the prompt is empty", out, fmt)
    # A relative path means the caller's directory, not the service's repo root.
    local = Path(workspace).expanduser()
    if local.exists():
        workspace = str(local.resolve())
    try:
        resolved = str(WorkspaceService(cfg).resolve(workspace))
    except (WorkspaceError, WorkbenchError) as exc:
        hint = " (add the directory to workbench.workspaces.roots to allow it)" if "roots" in str(exc) else ""
        return _refuse(f"{exc}{hint}", out, fmt)
    if approve == "sandboxed" and not sandbox_mod.available():
        return _refuse(
            "--approve sandboxed needs a usable bubblewrap sandbox; use --approve none",
            out,
            fmt,
        )
    if approve == "sandboxed":
        cfg = {**cfg, "workbench": {**(cfg.get("workbench") or {})}}
        cfg["workbench"]["runtime"] = {
            **(cfg["workbench"].get("runtime") or {}),
            "sandbox": "workspace-write",
        }
    # Always mark the run as unattended so delegate.choose() can filter by unattended_writers.
    cfg = {**cfg, "workbench": {**(cfg.get("workbench") or {})}}
    cfg["workbench"]["runtime"] = {
        **(cfg["workbench"].get("runtime") or {}),
        "unattended": True,
    }
    store = WorkbenchStore(store_path or paths.workbench_db())
    # `--timeout` is how long the caller will wait, and the run must be allowed that long
    # too: left at the mode's 1800 s default a 3-hour job failed at 30 minutes (2026-11-28).
    runtime_kwargs.setdefault("runtime_s", timeout_s)
    runtime = AgentRuntime(
        cfg, store=store, bus=EventBus(store), model_factory=model_factory, **runtime_kwargs
    )
    try:
        started = runtime.start(RunRequest(prompt.strip(), resolved, agent=agent, mode=mode, until=until.strip()))
    except WorkbenchError as exc:
        return _refuse(str(exc), out, fmt)
    run_id = started["run_id"]

    def emit(event: dict[str, Any]) -> None:
        if fmt == "jsonl":
            print(json.dumps(event, default=str), file=out, flush=True)
        elif fmt == "text" and event.get("kind") == "run.delta":
            print((event.get("data") or {}).get("text", ""), end="", file=out, flush=True)

    refused: list[str] = []
    try:
        payload = driver.drive(
            runtime,
            run_id,
            timeout_s=timeout_s,
            approve=approve,
            refused=refused,
            on_event=emit,
        )
    except KeyboardInterrupt:
        runtime.cancel(run_id)
        payload = runtime.inspect(run_id)
    row = payload["run"]
    timed_out = bool(payload.get("timed_out"))
    status = str(row["status"])
    if timed_out and status not in ("succeeded", "failed", "cancelled"):
        status = "cancelled"  # cancel was sent but has not landed; a run that really finished keeps its own outcome
    events = payload.get("events") or []
    terminal = next(
        (e for e in reversed(events) if e["kind"] in ("run.done", "run.failed", "run.cancelled")),
        {"data": {}},
    )["data"]
    steps = int(terminal.get("steps") or 0)
    text = str(terminal.get("text") or terminal.get("reason") or row.get("reason") or "")
    if timed_out and status == "cancelled":
        timeout_text = f"timed out after {timeout_s:g}s"
        if not text.startswith(timeout_text):
            text = f"{timeout_text}: {text}" if text else timeout_text
    if status == "cancelled":
        code = 3
    elif status == "succeeded":
        code = 0
    else:
        code = 2 if steps == 0 else 1
    if fmt == "json":
        report = {
            "ok": code == 0,
            "status": status,
            "run_id": run_id,
            "steps": steps,
            "tokens": terminal.get("usage") or {},
            "refused": refused,
            "text": text,
            "exit": code,
        }
        if timed_out and status == "cancelled":
            report["timed_out"] = True
        if payload.get("cancel_pending"):
            report["cancel_pending"] = True
        print(json.dumps(report, default=str), file=out)
    elif fmt == "text":
        streamed = "".join(str(e["data"].get("text") or "") for e in events if e["kind"] == "run.delta")
        if not streamed and text:
            print(text, file=out)
        elif streamed:
            print(file=out)
            # What the report adds to the streamed answer, such as a detail that may be made up.
            added = [part for part in text.split("\n\n") if part.strip() and part.strip() not in streamed]
            if status == "succeeded" and added:
                print("\n" + "\n\n".join(added), file=out)
        if code:
            print(f"[faraday] run {status}: {text}" if text else f"[faraday] run {status}", file=sys.stderr)
    return code
