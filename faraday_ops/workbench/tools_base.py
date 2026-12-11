"""What every workbench tool is made of: its context, its result, its preview and its errors."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import session as session_mod
from ..safety.protected_paths import protected_path_reason
from .procs import ProcessTable

MAX_OUTPUT = 16_000
PRIVATE_DENIED_TOOLS = frozenset(
    {
        "delegate",
        "web_fetch",
        "web_search",
        "mcp_call",
        "mcp_find",
        "memory_note",
        "quick_help",
        "trend_scout",
    }
)


class ToolError(RuntimeError):
    """A tool refused its request; the message is safe to show the owner."""


@dataclass(frozen=True)
class ToolContext:
    workspace: Path
    session: session_mod.Session
    timeout_s: float = 60.0
    max_output: int = MAX_OUTPUT
    cancel: threading.Event | None = None
    agent: str = ""
    mcp: Any = None
    # What this run has read, by path: the content hash it saw. A write to an
    # existing file the run has not read, or that changed since, is refused.
    reads: dict[str, str] = field(default_factory=dict)
    todos: list[dict[str, str]] = field(default_factory=list)
    # Set by the runtime: run a read-only sub-agent and return its answer.
    spawn: Callable[..., str] | None = None
    # off | read-only | workspace-write; see faraday_ops.workbench.sandbox.
    sandbox: str = "off"
    # The runtime's config, for tools that read Faraday's own registries.
    cfg: dict[str, Any] = field(default_factory=dict)
    store: Any = None
    # Background processes this run started; created on first use, killed at run end.
    procs: ProcessTable | None = None
    # Relative paths that were declined in this run (first write into a new
    # directory named like the workspace). Checked before writing.
    declined: set[str] = field(default_factory=set)
    # Checkpoint store and run id for pre-write snapshots; None/"" when disabled.
    checkpoints: Any = None
    run_id: str = ""
    # The project a conversation's worktree belongs to; None when the tools work in the project itself.
    project: Path | None = None
    delegate_count: int = 0
    # Tools that will not answer again in this run, and why (web_search after a robot check).
    refused: dict[str, str] = field(default_factory=dict)
    # Relative paths configured read-only for this run.
    readonly_paths: tuple[str, ...] = ()
    # What was previewed for delegate/quick_help so we can detect changes.
    previewed: dict[str, str] = field(default_factory=dict)
    # Set on a private turn: the restricted tool list is enforced again here so
    # a stale or repaired call cannot reopen a network path.
    private: bool = False
    subagent: bool = False
    attended: bool = True
    # The helpers this position lists in the Team view (seat `delegate:`); empty means no limit.
    seat_helpers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        root = Path(self.workspace).expanduser()
        try:
            resolved = root.resolve(strict=True)
        except OSError as exc:
            raise ToolError(f"workspace is not available: {root}: {exc}") from exc
        if not resolved.is_dir():
            raise ToolError(f"workspace is not a directory: {resolved}")
        object.__setattr__(self, "workspace", resolved)
        object.__setattr__(self, "timeout_s", max(1.0, float(self.timeout_s)))
        object.__setattr__(self, "max_output", max(1000, int(self.max_output)))

    def resolve(
        self,
        value: str | os.PathLike[str] | None = ".",
        *,
        must_exist: bool = False,
        write: bool = False,
    ) -> Path:
        """Resolve one relative path, refusing traversal and symlink escapes.

        With `write`, paths git or Python would later execute from on the
        owner's side (`.git` at any depth, a virtualenv, `*.pth`,
        `pyvenv.cfg`) are refused: they may be read, never changed.
        """
        text = str(value if value is not None else ".").strip()
        if not text or "\x00" in text:
            raise ToolError("path must be a non-empty relative path")
        candidate = Path(text)
        if candidate.is_absolute():
            # Models are told the workspace's absolute path and use it. An
            # absolute path inside the workspace is the same file; anything
            # else is still refused.
            try:
                candidate = candidate.relative_to(self.workspace)
            except ValueError:
                raise ToolError("absolute paths are refused") from None
            if not candidate.parts:
                candidate = Path(".")
            text = str(candidate)
        if any(part in ("..", ".") for part in candidate.parts):
            raise ToolError("path traversal is refused")
        target = self.workspace / candidate
        try:
            resolved = target.resolve(strict=must_exist)
        except FileNotFoundError:
            if must_exist:
                raise ToolError(f"no such file: {candidate}") from None
            try:
                parent = target.parent.resolve(strict=True)
            except OSError as exc:
                raise ToolError(f"parent is not available: {candidate}") from exc
            resolved = parent / target.name
        except OSError as exc:
            raise ToolError(f"cannot resolve {candidate}: {exc}") from exc
        if not resolved.is_relative_to(self.workspace):
            raise ToolError("path escapes the workspace")
        if must_exist and not resolved.exists():
            raise ToolError(f"no such file: {candidate}")
        if write:
            why = protected_reason(self.workspace, resolved)
            if why:
                raise ToolError(f"{candidate} is protected: {why}")
            # Also check hard-protected paths and configured read-only folders.
            cfg_ro = (self.cfg.get("safety") or {}).get("readonly_paths") or ()
            combined = tuple(
                str(item).strip()
                for item in (*self.readonly_paths, *cfg_ro)
                if str(item).strip()
            )
            why2 = protected_path_reason(resolved, readonly_paths=combined)
            if why2:
                raise ToolError(f"{candidate} is protected: {why2}")
        return resolved


def protected_reason(workspace: Path, path: Path) -> str:
    """Why a write to `path` would plant code the owner's side runs, or ''."""
    relative = path.relative_to(workspace)
    if ".git" in relative.parts:
        return "git runs programs named in .git on the owner's side"
    if path.name == "pyvenv.cfg" or path.suffix == ".pth":
        return "Python runs .pth files and virtualenv config on the owner's side"
    for parent in path.parents:
        if parent == workspace or not parent.is_relative_to(workspace):
            break
        if (parent / "pyvenv.cfg").is_file():
            return f"{parent.relative_to(workspace)} is a virtualenv"
    return ""


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    output: str = ""
    error: str = ""
    exit_code: int | None = None
    duration_ms: int = 0
    truncated: bool = False
    data: dict[str, Any] = field(default_factory=dict)
    # An image the model should see next turn: {"mime", "b64"}. Never serialised
    # into events or data; the runtime turns it into a user message.
    image: dict[str, str] | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
        }
        if self.data:
            payload["data"] = self.data
        return payload


@dataclass(frozen=True)
class ToolPreview:
    action: str
    target: str
    diff: str = ""
    command: tuple[str, ...] = ()
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "target": self.target,
            "diff": self.diff,
            "command": list(self.command),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    kind: str
    handler: Callable[[ToolContext, dict[str, Any]], ToolResult]
    preview: Callable[[ToolContext, dict[str, Any]], ToolPreview] | None = None


def _bounded(text: str, limit: int) -> tuple[str, bool]:
    raw = str(text or "")
    if len(raw) <= limit:
        return raw, False
    return raw[:limit] + "\n… output truncated …\n", True


def _bounded_ends(text: str, limit: int) -> tuple[str, bool]:
    """Keep the start and, mostly, the end: what went wrong with a command is in its last lines."""
    raw = str(text or "")
    if len(raw) <= limit:
        return raw, False
    marker = "\n… output truncated …\n"
    room = max(2, limit - len(marker))
    head = room * 3 // 10
    return f"{raw[:head]}{marker}{raw[-(room - head):]}", True


def _bounded_data(data: dict[str, Any], limit: int) -> dict[str, Any]:
    if not data:
        return {}
    raw = json.dumps(data, default=str)
    if len(raw) <= limit:
        return data
    return {"truncated": True, "bytes": len(raw), "preview": raw[:limit]}


def _fail(message: str, *, code: int | None = None) -> ToolResult:
    return ToolResult(False, error=message, exit_code=code)


def test_timeout_s(ctx: ToolContext) -> float:
    """Timeout for test_run: workbench.runtime.test_timeout_s, or max(ctx.timeout_s, 240.0)."""
    wb = ctx.cfg.get("workbench") if isinstance(ctx.cfg, dict) else None
    rt = wb.get("runtime") if isinstance(wb, dict) else None
    raw = rt.get("test_timeout_s") if isinstance(rt, dict) else None
    if raw is not None:
        return max(1.0, float(raw))
    return max(ctx.timeout_s, 240.0)


def _schema(
    properties: dict[str, Any], required: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }
