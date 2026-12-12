"""The node side of hub-driven desktop control (plan task D6).

This module is the entry point for desktop jobs that the hub sends to a node.
It enforces the node's own policy: the `desktop.remote` setting must be true,
the action must be in `ACTIONS`, and the node's own grant system decides whether
the action is allowed.

The hub can never create or extend a grant; it may only send `revoke` as a kill
switch. Every other action passes through the node's own `_authorize`, password
guard, lock refusal, rate limit and journal, because the node calls the same
public `faraday_ops.desktop` functions.
"""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import desktop as desktop_mod
from .agent import NodeError

ACTIONS = (
    "status",
    "windows",
    "screenshot",
    "type_text",
    "key",
    "move",
    "click",
    "scroll",
    "drag",
    "focus",
    "revoke",
)

MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024  # 8 MB


def run(payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Run a desktop action on this node, subject to the node's own policy.

    The payload is `{"action": str, "args": dict}`. The action must be in
    `ACTIONS`. If `desktop.remote` is not true in the node's config, every
    action except `revoke` raises `NodeError`.

    Returns the result dict from the underlying `faraday_ops.desktop` function.
    For `screenshot`, the result carries `"png_b64"` and `"sha256"`.
    """
    action = str(payload.get("action") or "")
    args = payload.get("args") if isinstance(payload.get("args"), dict) else {}

    if action == "grant":
        raise NodeError("the hub cannot create a grant; the owner creates it on the node")

    if action not in ACTIONS:
        raise NodeError(f"unknown desktop action {action!r}; choose one of {', '.join(ACTIONS)}")

    # Check the node's own policy: desktop.remote must be true, except for revoke.
    if action != "revoke":
        remote_enabled = config_mod.get(cfg, "desktop", "remote", default=False)
        if not remote_enabled:
            raise NodeError(
                "desktop control from the hub is off on this node; "
                "set desktop.remote: true in this node's config after the security review"
            )

    # Dispatch to the appropriate desktop function.
    try:
        if action == "status":
            result = desktop_mod.status(cfg)
        elif action == "windows":
            result = desktop_mod.windows(cfg, limit=int(args.get("limit", 60)))
        elif action == "screenshot":
            result = _screenshot_with_hash(cfg, args)
        elif action == "type_text":
            result = desktop_mod.type_text(cfg, str(args.get("text", "")))
        elif action == "key":
            result = desktop_mod.key(cfg, str(args.get("combo", "")))
        elif action == "move":
            result = desktop_mod.move(cfg, int(args.get("x", 0)), int(args.get("y", 0)))
        elif action == "click":
            result = desktop_mod.click(
                cfg,
                int(args.get("x", 0)),
                int(args.get("y", 0)),
                button=int(args.get("button", 1)),
                count=int(args.get("count", 1)),
            )
        elif action == "scroll":
            result = desktop_mod.scroll(
                cfg,
                int(args.get("x", 0)),
                int(args.get("y", 0)),
                clicks=int(args.get("clicks", 3)),
            )
        elif action == "drag":
            start = args.get("start", [0, 0])
            end = args.get("end", [0, 0])
            result = desktop_mod.drag(
                cfg,
                (int(start[0]), int(start[1])),
                (int(end[0]), int(end[1])),
                button=int(args.get("button", 1)),
                steps=int(args.get("steps", 12)),
            )
        elif action == "focus":
            window_id = args.get("window_id")
            result = desktop_mod.focus(cfg, int(window_id) if window_id else None)
        elif action == "revoke":
            result = desktop_mod.revoke(cfg, actor="hub", grant_id=args.get("grant_id"))
        else:
            raise NodeError(f"unknown desktop action {action!r}")
    except Exception as exc:
        # Wrap any exception from the desktop module in a NodeError.
        raise NodeError(f"desktop action {action!r} failed: {exc}") from exc
    finally:
        # Ensure the backend releases any held button or key, even on failure.
        try:
            backend = desktop_mod._backend()
            if hasattr(backend, "release_all"):
                backend.release_all()
        except Exception:  # noqa: BLE001, S110 - a failure to release is not fatal
            pass

    return result


def _screenshot_with_hash(cfg: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Capture the screen, base64-encode it, and check its size."""
    result = desktop_mod.screenshot(cfg)
    if not result.get("ok"):
        return result

    path = result.get("path")
    if not path:
        return result

    try:
        payload = Path(path).read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"could not read the capture: {exc}"}

    if len(payload) > MAX_SCREENSHOT_BYTES:
        return {"ok": False, "error": f"the capture is {len(payload)} bytes, over the {MAX_SCREENSHOT_BYTES} limit"}

    result["png_b64"] = base64.b64encode(payload).decode("ascii")
    result["sha256"] = hashlib.sha256(payload).hexdigest()
    return result