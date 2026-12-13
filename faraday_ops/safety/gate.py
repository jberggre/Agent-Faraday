"""Gate pipeline — runs every guard in order for a tool call."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from faraday_ops.safety.provenance import ProvenanceRecord


@dataclass(frozen=True)
class GateResult:
    """Immutable result of the full gate pipeline."""
    allowed: bool
    reason: str = ""
    stage: str = ""  # "refusal", "protected_path", "outbound", "provenance", "action_check", or "" when allowed
    needs_approval: bool = False


def check_tool_call(
    cfg: dict[str, Any],
    *,
    tool: str,
    kind: str,
    arguments: dict[str, Any],
    original_request: str = "",
    primary_model: str = "",
    verifier_call=None,
    home=None,
    provenance: ProvenanceRecord | None = None,
    destination_boundary: str = "external_cloud",
    destination_id: str = "",
    explicit_approval_digest: str = "",
    trusted_node_classifications: tuple[str, ...] = (),
) -> GateResult:
    """Run every guard in order and return a GateResult.

    Order of checks:
    1. D1 — hard refusal via check_hard_refusal
    2. G4 — protected-path check for kind "write"
    3. D2 — outbound scan for kinds "network" and "delegate"
    3b. Provenance cross-boundary transfer check when provenance is supplied
    4. D3 — outward action check for specific tools

    Parameters
    ----------
    cfg:
        Configuration dict (must have ``safety`` key with ``readonly_paths`` list).
    tool:
        The tool name being called (e.g. "fs_write", "web_fetch", "mcp_call").
    kind:
        One of "read", "write", "network", "delegate".
    arguments:
        Tool arguments dict.
    original_request:
        The user's original request text (used by D3).
    primary_model:
        The model currently handling the request (used by D3 to pick a different verifier).
    verifier_call:
        Optional callable ``(model, prompt) -> str`` returning JSON text from the verifier.
    home:
        Optional Path or string for home directory (used by protected_path_reason).

    Returns
    -------
    GateResult
    """
    # ---- Stage 1: D1 hard refusal ----
    from faraday_ops.safety.refusals import check_hard_refusal, RefusalResult

    action = {"tool": tool, "arguments": arguments}
    refusal: RefusalResult = check_hard_refusal(action, cfg=cfg, approved=True)
    if refusal.refused:
        return GateResult(
            allowed=False,
            reason=refusal.reason,
            stage="refusal",
        )

    # ---- Stage 2: G4 protected-path (only for kind "write") ----
    from faraday_ops.safety.protected_paths import protected_path_reason

    if kind == "write":
        path_keys = ("path", "paths", "file", "files", "target", "dest")
        readonly_paths = (cfg.get("safety") or {}).get("readonly_paths", [])
        for key in path_keys:
            val = arguments.get(key)
            if val is None:
                continue
            values: list[str] = []
            if isinstance(val, str):
                values = [val]
            elif isinstance(val, (list, tuple)):
                values = [str(v) for v in val if isinstance(v, str)]
            for p in values:
                reason = protected_path_reason(p, home=home, readonly_paths=readonly_paths)
                if reason:
                    return GateResult(
                        allowed=False,
                        reason=reason,
                        stage="protected_path",
                    )

    # ---- Stage 3: D2 outbound scan (only for "network" and "delegate") ----
    from faraday_ops.safety.outbound_guard import scan_outbound, OutboundScanResult

    if kind in ("network", "delegate"):
        # Join all string argument values into one text blob
        parts: list[str] = []
        for v in arguments.values():
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, (list, tuple)):
                for item in v:
                    if isinstance(item, str):
                        parts.append(item)
        text_blob = " ".join(parts)
        scan_result: OutboundScanResult = scan_outbound(text_blob, channel=tool, cfg=cfg)
        if scan_result.blocked:
            return GateResult(
                allowed=False,
                reason=scan_result.reason,
                stage="outbound",
            )

    # ---- Stage 3b: Provenance transfer policy (when provenance supplied) ----
    if kind in ("network", "delegate") and provenance is not None:
        from faraday_ops.safety.provenance import check_transfer_policy

        decision = check_transfer_policy(
            provenance,
            destination_boundary,
            destination_id=destination_id,
            explicit_approval_digest=explicit_approval_digest,
            trusted_node_classifications=trusted_node_classifications,
        )
        if not decision.allowed:
            return GateResult(
                allowed=False,
                reason=decision.reason,
                stage="provenance",
                needs_approval=decision.requires_approval,
            )

    # ---- Stage 4: D3 outward action check ----
    from faraday_ops.safety.action_check import check_outward_action, ActionCheckResult

    outward_tools = frozenset({"mcp_call", "delegate", "image_generate"})
    # web_fetch only goes to D3 when it has a non-GET method argument
    if tool == "web_fetch":
        _method = str(arguments.get("method") or "GET").upper()
        needs_d3 = _method != "GET"
    else:
        needs_d3 = tool in outward_tools

    if needs_d3:
        # Map tool names to outward action kinds that check_outward_action recognises.
        _TOOL_TO_ACTION_KIND: dict[str, str] = {
            "mcp_call": "send",
            "delegate": "send",
            "image_generate": "send",
            "web_fetch": "send",
        }
        action_kind_for_d3 = _TOOL_TO_ACTION_KIND.get(tool, "send")

        # Build the action dict for check_outward_action
        action_dict: dict[str, Any] = {
            "action_kind": action_kind_for_d3,
            "content": json.dumps({"tool": tool, "arguments": arguments}, sort_keys=True, default=str),
            "summary": f"Tool call: {tool}",
        }

        result: ActionCheckResult = check_outward_action(
            action_dict,
            original_request,
            cfg=cfg,
            primary_model=primary_model,
            verifier_call=verifier_call,
        )

        # A failed or unavailable check holds the call for the owner; never auto-allow.
        if result.blocked or not result.passed_check:
            return GateResult(
                allowed=True,
                reason=result.reason,
                stage="action_check",
                needs_approval=True,
            )

    # All stages passed
    return GateResult(allowed=True)
