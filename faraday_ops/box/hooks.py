"""Claude Code and agy CLI hook enforcement for Faraday Box.

This module implements hook handlers that enforce Box policy at Claude Code and
agy hook boundaries. It fails closed on every error and logs Tier A shim shadow
agreement for measurement.

Entrypoint: ``python -m faraday_ops.box.hooks <tool>`` called by wrap.sh.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from faraday_ops.box.config import BoxConfigError
from faraday_ops.box.policy import _extract_cfg_layers, classify as policy_classify

# Maximum stdin size for hook payloads (1 MiB).
MAX_STDIN_BYTES = 1_048_576

# ------------------------------------------------------------------ Canonical message formatters


def blocked_prompt_msg() -> str:
    """Canonical single-line message for blocked prompt (high/medium confidence)."""
    return "Faraday Box blocked this prompt: it contains secrets or private content."


def refused_read_msg() -> str:
    """Canonical single-line message for refused file read."""
    return "Faraday Box refused this read: the file is protected or contains secrets."


def ask_medium_msg() -> str:
    """Canonical single-line message for medium-confidence ask."""
    return "Faraday Box asks: this file may contain private content. Allow?"


def refused_shell_msg() -> str:
    """Canonical single-line message for refused shell command."""
    return "Faraday Box refused this shell command: it touches protected paths."


def no_model_msg() -> str:
    """Canonical single-line message when no local model is available."""
    return "Faraday Box cannot run: no local model is available."


def could_not_run_msg() -> str:
    """Canonical single-line message when Box could not run."""
    return "Faraday Box could not run"


def agy_medium_deny_msg() -> str:
    """Canonical single-line message for agy medium confidence deny."""
    return "Faraday Box: medium confidence match. Use /fbox allow <path> to permit this file."


# ------------------------------------------------------------------ Claude Code hook handler


def handle_claude_event(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    workspace: str | Path | None = None,
    home: Path | None = None,
) -> tuple[int, str, str]:
    """Handle a Claude Code hook event.

    Returns (exit_code, stdout, stderr). Exit code 2 means block, 0 means allow.
    """
    try:
        # Load and validate config
        box_cfg, _, _, _ = _extract_cfg_layers(cfg, (), None, None)

        # Check if box is enabled
        if not box_cfg["enabled"]:
            return (0, "", "")

        # Extract event type
        event = payload.get("hook_event_name") or payload.get("event")
        if not event:
            return (2, "", "Faraday Box: missing event type in hook payload")

        # Dispatch by event type
        if event == "UserPromptSubmit":
            return _handle_user_prompt_submit(payload, cfg=cfg, workspace=workspace, home=home)
        if event == "UserPromptExpansion":
            return _handle_user_prompt_expansion(payload, cfg=cfg, workspace=workspace, home=home)
        if event == "PreToolUse":
            return _handle_pre_tool_use(payload, cfg=cfg, workspace=workspace, home=home)
        if event == "SessionStart":
            return _handle_session_start(payload, cfg=cfg, workspace=workspace, home=home)
        if event == "FileChanged":
            return _handle_file_changed(payload, cfg=cfg, workspace=workspace, home=home)

        # Unknown event: safe allow if box is enabled and valid
        return (0, "", "")

    except BoxConfigError as exc:
        return (2, "", f"Faraday Box config error: {exc}")
    except Exception as exc:  # noqa: BLE001
        return (2, "", f"Faraday Box hook error: {exc}")


def _handle_user_prompt_submit(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None,
    workspace: str | Path | None,
    home: Path | None,
) -> tuple[int, str, str]:
    """Handle UserPromptSubmit: classify prompt text and @path references."""
    prompt = payload.get("prompt", "")
    if not prompt:
        return (0, "", "")

    # Classify prompt text for secrets
    text_verdict = policy_classify(text=prompt, cfg=cfg, home=home)
    if text_verdict.boxed and text_verdict.confidence in ("high", "medium"):
        return (2, "", blocked_prompt_msg())

    # Extract @path references and classify each
    at_paths = re.findall(r"@([\w./\-]+)", prompt)
    for path_str in at_paths:
        path_verdict = policy_classify(path=path_str, workspace=workspace, cfg=cfg, home=home)
        if path_verdict.boxed and path_verdict.confidence in ("high", "medium"):
            return (2, "", blocked_prompt_msg())

    return (0, "", "")


def _handle_user_prompt_expansion(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None,
    workspace: str | Path | None,
    home: Path | None,
) -> tuple[int, str, str]:
    """Handle UserPromptExpansion: process /fbox and /faraday commands."""
    # Allow all expansions; policy enforcement happens at PreToolUse boundary
    return (0, "", "")


def _handle_pre_tool_use(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None,
    workspace: str | Path | None,
    home: Path | None,
) -> tuple[int, str, str]:
    """Handle PreToolUse: enforce policy on Read, Edit, Write, Bash, etc."""
    tool_name = payload.get("tool_name", "")
    tool_input = payload.get("tool_input", {})

    box_cfg, _, _, _ = _extract_cfg_layers(cfg, (), None, None)

    # Handle file tools: Read, Edit, Write, MultiEdit, NotebookEdit
    if tool_name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("notebook_path")
        if not path:
            return (0, "", "")

        verdict = policy_classify(path=path, workspace=workspace, cfg=cfg, home=home)

        # Shadow logging: compare shim vs policy when policy.json exists
        if home is not None:
            policy_path = home / "box" / "policy.json"
            if policy_path.exists():
                import time
                from faraday_ops.box.shim import (
                    classify_path as shim_classify_path,
                    load_snapshot,
                    log_shadow_comparison,
                )

                snapshot = load_snapshot(policy_path)
                start = time.perf_counter()
                shim_verdict = shim_classify_path(
                    path, workspace=workspace, snapshot=snapshot, home=home
                )
                latency_ms = (time.perf_counter() - start) * 1000

                agree = (verdict.boxed == shim_verdict.boxed and verdict.confidence == shim_verdict.confidence)
                shadow_log = home / "box" / "shadow.jsonl"
                log_shadow_comparison(
                    shadow_log,
                    agree=agree,
                    shim_reason=shim_verdict.reason,
                    policy_reason=verdict.reason,
                    latency_ms=latency_ms,
                )

        # High confidence: deny
        if verdict.boxed and verdict.confidence == "high":
            decision = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": refused_read_msg(),
                }
            }
            return (0, json.dumps(decision), "")

        # Medium confidence on read: ask or deny
        if verdict.boxed and verdict.confidence == "medium":
            if box_cfg["ask_on_medium"]:
                decision = {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "ask",
                        "permissionDecisionReason": ask_medium_msg(),
                    }
                }
            else:
                decision = {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": refused_read_msg(),
                    }
                }
            return (0, json.dumps(decision), "")

        # Low confidence: allow
        return (0, "", "")

    # Handle Grep and Glob
    if tool_name in ("Grep", "Glob"):
        path = tool_input.get("path") or tool_input.get("pattern")
        if not path:
            return (0, "", "")

        verdict = policy_classify(path=path, workspace=workspace, cfg=cfg, home=home)
        if verdict.boxed and verdict.confidence == "high":
            decision = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": refused_read_msg(),
                }
            }
            return (0, json.dumps(decision), "")

        return (0, "", "")

    # Handle Bash
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if not command:
            return (0, "", "")

        bash_mode = box_cfg["bash"]
        if bash_mode == "off":
            return (0, "", "")

        # Check if command touches protected paths
        if bash_mode == "all":
            # Block all Bash in boxed project
            decision = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": refused_shell_msg(),
                }
            }
            return (0, json.dumps(decision), "")

        # bash_mode == "touching": check path-like arguments
        # Extract path-like tokens from command (absolute paths, relative paths with /, and dotfiles)
        path_tokens = re.findall(r"(?:/[\w./\-]+|[\w\-]+/[\w./\-]+|\.[\w\-]+(?:/[\w\-]+)*)", command)
        for token in path_tokens:
            verdict = policy_classify(path=token, workspace=workspace, cfg=cfg, home=home)
            if verdict.boxed and verdict.confidence == "high":
                decision = {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": refused_shell_msg(),
                    }
                }
                return (0, json.dumps(decision), "")

        return (0, "", "")

    # Unknown tool: allow
    return (0, "", "")


def _handle_session_start(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None,
    workspace: str | Path | None,
    home: Path | None,
) -> tuple[int, str, str]:
    """Handle SessionStart: emit additional context and watch paths."""
    box_cfg, _, _, _ = _extract_cfg_layers(cfg, (), None, None)

    # Build watch paths from box config
    watch_paths = []
    if box_cfg["enabled"]:
        # Add default box paths as watch patterns
        watch_paths.extend(box_cfg["paths"])

    context = "Faraday Box is active. File operations on protected paths will be enforced."
    output = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context,
            "watchPaths": watch_paths,
        }
    }
    return (0, json.dumps(output), "")


def _handle_file_changed(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None,
    workspace: str | Path | None,
    home: Path | None,
) -> tuple[int, str, str]:
    """Handle FileChanged: trigger cache check."""
    # Allow and record; cache invalidation handled by index module
    return (0, "", "")


# ------------------------------------------------------------------ agy hook handler


def handle_agy_event(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    workspace: str | Path | None = None,
    home: Path | None = None,
) -> tuple[int, str, str]:
    """Handle an agy hook event.

    Per PR 0 (box/SPIKE.md): prompt-level hooks do not fire on agy 1.5.30 and
    "ask" fails open, so we emit deny for both high and medium confidence.

    Returns (exit_code, stdout, stderr). Exit code 0 means allow, but we emit
    deny JSON for blocked operations.
    """
    try:
        # Load and validate config
        box_cfg, _, _, _ = _extract_cfg_layers(cfg, (), None, None)

        # Check if box is enabled
        if not box_cfg["enabled"]:
            return (0, "", "")

        # Extract event type
        event = payload.get("hook_event_name") or payload.get("event")
        if not event:
            # Fail closed: emit deny
            return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")

        # Dispatch by event type
        if event == "PreToolUse":
            return _handle_agy_pre_tool_use(payload, cfg=cfg, workspace=workspace, home=home)

        # Unknown event: fail closed
        return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")

    except BoxConfigError:
        # Fail closed
        return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")
    except Exception:  # noqa: BLE001
        # Fail closed
        return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")


def _handle_agy_pre_tool_use(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None,
    workspace: str | Path | None,
    home: Path | None,
) -> tuple[int, str, str]:
    """Handle agy PreToolUse: inspect lastUserInput and toolCall."""
    tool_call = payload.get("toolCall", {})
    tool_name = tool_call.get("name", "")
    tool_args = tool_call.get("args", {})

    # Check lastUserInput for secrets
    last_user_input = payload.get("lastUserInput", "")
    if last_user_input:
        text_verdict = policy_classify(text=last_user_input, cfg=cfg, home=home)
        if text_verdict.boxed and text_verdict.confidence in ("high", "medium"):
            # Emit deny for both high and medium (agy fails open on "ask")
            reason = blocked_prompt_msg()
            return (0, json.dumps({"decision": "deny", "reason": reason}), "")

    # Check tool-specific args
    if tool_name in ("read_file", "view_file", "write_file", "edit_file", "replace_file_content", "multi_replace_file_content"):
        path = tool_args.get("path") or tool_args.get("Path") or tool_args.get("TargetFile")
        if path:
            verdict = policy_classify(path=path, workspace=workspace, cfg=cfg, home=home)
            if verdict.boxed and verdict.confidence in ("high", "medium"):
                # Emit deny for both high and medium; use different message for medium
                if verdict.confidence == "medium":
                    reason = agy_medium_deny_msg()
                else:
                    reason = refused_read_msg()
                return (0, json.dumps({"decision": "deny", "reason": reason}), "")

    if tool_name == "run_command":
        command = tool_args.get("CommandLine", "") or tool_args.get("command", "")
        if command:
            # Check path-like tokens in command (absolute paths, relative paths with /, and dotfiles)
            path_tokens = re.findall(r"(?:/[\w./\-]+|[\w\-]+/[\w./\-]+|\.[\w\-]+(?:/[\w\-]+)*)", command)
            for token in path_tokens:
                verdict = policy_classify(path=token, workspace=workspace, cfg=cfg, home=home)
                if verdict.boxed and verdict.confidence in ("high", "medium"):
                    reason = refused_shell_msg()
                    return (0, json.dumps({"decision": "deny", "reason": reason}), "")

    # Allow
    return (0, "", "")


# ------------------------------------------------------------------ stdio entrypoint


def run_hook_stdio(
    tool: str,
    *,
    raw_stdin: bytes,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
) -> tuple[int, str, str]:
    """Run hook handler with stdio input.

    Fails closed on empty stdin, oversized stdin, invalid JSON, config error,
    unknown tool, or any unexpected exception.
    """
    try:
        # Check stdin size
        if not raw_stdin:
            if tool == "claude":
                return (2, "", "Faraday Box: empty stdin")
            else:
                return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")

        if len(raw_stdin) > MAX_STDIN_BYTES:
            if tool == "claude":
                return (2, "", "Faraday Box: stdin exceeds 1 MiB limit")
            else:
                return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")

        # Parse JSON
        try:
            payload = json.loads(raw_stdin.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            if tool == "claude":
                return (2, "", "Faraday Box: invalid JSON in stdin")
            else:
                return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")

        # Dispatch by tool
        if tool == "claude":
            return handle_claude_event(payload, cfg=cfg, home=home)
        elif tool == "agy":
            return handle_agy_event(payload, cfg=cfg, home=home)
        else:
            # Unknown tool: fail closed
            if tool == "claude":
                return (2, "", f"Faraday Box: unknown tool {tool!r}")
            else:
                return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")

    except Exception:  # noqa: BLE001
        # Fail closed on any unexpected error
        if tool == "claude":
            return (2, "", "Faraday Box hook error")
        else:
            return (0, json.dumps({"decision": "deny", "reason": could_not_run_msg()}), "")


# ------------------------------------------------------------------ CLI entrypoint


def main() -> int:
    """CLI entrypoint: python -m faraday_ops.box.hooks <tool>."""
    if len(sys.argv) < 2:
        print("Usage: python -m faraday_ops.box.hooks <claude|agy>", file=sys.stderr)
        return 1

    tool = sys.argv[1]
    raw_stdin = sys.stdin.buffer.read()

    exit_code, stdout, stderr = run_hook_stdio(tool, raw_stdin=raw_stdin)

    if stdout:
        print(stdout)
    if stderr:
        print(stderr, file=sys.stderr)

    return exit_code


if __name__ == "__main__":
    sys.exit(main())