"""D3: Independent local-model action check before any outward action.

This module implements a three-stage safety pipeline:
  D1 — hard refusal (immutable guardrails)
  D2 — outbound content guard (PII / sensitive data)
  D3 — independent local-model verification (fail-closed)

Every outward action must pass all three stages before it is allowed to
proceed.  The D3 stage *never* approves an action on its own; it only
reports whether the proposed action matches the original request.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from faraday_ops import needs_owner as needs_owner_mod
from faraday_ops.safety.outbound_guard import OutboundScanResult, scan_outbound
from faraday_ops.safety.refusals import RefusalResult, _PURCHASE_ACTION_KINDS, check_hard_refusal

# --------------------------------------------------------------------------- Constants

OUTWARD_ACTION_KINDS = frozenset({"send", "post", "delete", "create_account", "sign", "purchase"}) | _PURCHASE_ACTION_KINDS

_CLOUD_INDICATORS = frozenset({"claude", "gemini", "gpt", "openai", "anthropic", "opencode"})


# --------------------------------------------------------------------------- Data class

@dataclass(frozen=True)
class ActionCheckResult:
    """Immutable result of an outward-action safety check."""
    blocked: bool
    passed_check: bool
    approved: bool = False  # ALWAYS False — this check can NEVER approve by itself
    requires_owner_approval: bool = True
    stage: str = ""
    reason: str = ""
    verifier_model: str = ""
    needs_owner_id: str = ""


class IndependentModelRefused(Exception):
    """Raised when no independent local model is available for D3 verification."""



# --------------------------------------------------------------------------- Helpers

def _is_local_tag(tag: str) -> bool:
    """Return True when *tag* looks like a local Ollama model (not cloud)."""
    low = tag.lower()
    return not any(ind in low for ind in _CLOUD_INDICATORS)


def choose_independent_local_model(
    primary_model: str,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Pick a local Ollama model tag that is *not* the primary model.

    Collects local model tags from ``cfg["models"]["roster"]`` (values under
    roles like dispatcher, architect, builder, vision).  Skips any tag whose
    name contains cloud-vendor indicators.

    Falls back to a built-in list when fewer than 2 local models are found.
    Raises ``ValueError`` when no distinct local model exists.
    """
    roster = (cfg or {}).get("models", {}).get("roster", {})
    candidates: list[str] = []
    for role_name, role_entry in roster.items():
        if str(role_name).strip().lower() == "embedder":
            continue
        if isinstance(role_entry, dict):
            model_tag = str(role_entry.get("model", "")).strip()
        else:
            model_tag = str(role_entry).strip()
        if model_tag and _is_local_tag(model_tag):
            candidates.append(model_tag)

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            unique.append(c)
    candidates = unique

    if len(candidates) < 2:
        # Cannot proceed without a second local model — do not invent tags.
        raise IndependentModelRefused(
            "No independent local model available. "
            "needs a second local model; set models.roster"
        )

    primary_stripped = primary_model.strip()
    distinct = [c for c in candidates if c != primary_stripped]
    if not distinct:
        raise ValueError(
            f"No independent local model available (primary={primary_stripped!r}, "
            f"candidates={candidates!r})"
        )
    return distinct[0]


def _default_local_verifier(
    model: str,
    prompt: str,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Call the local Ollama instance and return its JSON response text.

    Only talks to loopback (127.0.0.1 / localhost).  Never sends data to a
    cloud endpoint.
    """
    host = (cfg or {}).get("models", {}).get("local_ollama_host", "http://127.0.0.1:11434")
    # Safety: only allow loopback — exact hostname match, not prefix.
    parsed = urllib.parse.urlparse(host)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError(
            f"Local verifier must use loopback; got {host!r}. "
            "Never send data to a cloud endpoint."
        )
    url = f"{host.rstrip('/')}/api/generate"
    payload = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "format": "json",
        }
    ).encode("utf-8")
    from .. import gpu as gpu_mod

    gpu_mod.prepare_provider_vram(cfg or {}, "ollama")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data.get("response", ""))


def _extract_json(text: str) -> dict[str, Any] | None:
    """Try to extract a JSON object from *text* (raw or fenced)."""
    # Strip markdown fences if present
    fenced = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else text.strip()
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            return obj
    except (json.JSONDecodeError, ValueError):
        pass
    return None


# --------------------------------------------------------------------------- Public API

def check_outward_action(
    action: dict[str, Any],
    original_request: str,
    *,
    cfg: dict[str, Any] | None = None,
    primary_model: str = "",
    verifier_call=None,
    explicit_sensitive_ok: bool = False,
) -> ActionCheckResult:
    """Run the three-stage safety pipeline on an outward action.

    Parameters
    ----------
    action:
        Dict describing the proposed outward action (``action_kind``, ``content``,
        ``recipients``, etc.).
    original_request:
        The user's original request text for comparison in D3.
    cfg:
        Optional configuration overlay.
    primary_model:
        The model currently handling the request; D3 picks a *different* local
        model to verify.
    verifier_call:
        Optional callable ``(model, prompt) -> str`` that returns JSON text from
        the verifier model.  Defaults to ``_default_local_verifier``.
    explicit_sensitive_ok:
        Forwarded to the D2 outbound guard when scanning action content.

    Returns
    -------
    ActionCheckResult
    """
    # ---- Stage D1: hard refusal (immutable guardrails) ----
    refusal: RefusalResult = check_hard_refusal(action, cfg=cfg, approved=False)
    if refusal.refused:
        return ActionCheckResult(
            blocked=True,
            passed_check=False,
            approved=False,
            requires_owner_approval=True,
            stage="d1_refusal",
            reason=refusal.reason,
        )

    # ---- Stage D2: outbound content guard (PII / sensitive data) ----
    action_content = str(action.get("content") or "") + "\n" + str(action.get("summary") or "")
    scan: OutboundScanResult = scan_outbound(
        action_content,
        channel=str(action.get("action_kind") or "outbound"),
        cfg=cfg,
        explicit_sensitive_ok=explicit_sensitive_ok,
    )
    if scan.blocked:
        return ActionCheckResult(
            blocked=True,
            passed_check=False,
            approved=False,
            requires_owner_approval=True,
            stage="d2_outbound_guard",
            reason=scan.reason,
        )

    # ---- Check whether this is an outward action at all ----
    action_kind = str(action.get("action_kind") or "").strip().lower()
    if action_kind not in OUTWARD_ACTION_KINDS:
        return ActionCheckResult(
            blocked=False,
            passed_check=True,
            approved=False,
            requires_owner_approval=False,
            stage="non_outward",
        )

    # ---- Stage D3: independent local-model verification ----
    try:
        model = choose_independent_local_model(primary_model, cfg)
    except IndependentModelRefused as exc:
        item_id = ""
        reason = str(exc)
        queued = needs_owner_mod.record(
            cfg or {},
            title=f"Action check blocked {action_kind}",
            detail=reason,
            kind="blocker",
            source="safety.action_check",
        )
        item_id = str((queued.get("item") or {}).get("id") or "")
        return ActionCheckResult(
            blocked=True,
            passed_check=False,
            approved=False,
            requires_owner_approval=True,
            stage="d3_no_independent_model",
            reason=reason,
            needs_owner_id=item_id,
        )

    recipients = action.get("recipients") or []
    if isinstance(recipients, str):
        recipients = [recipients]

    prompt_text = (
        f"Compare the original request to the proposed outward action. "
        f"Return ONLY a JSON object with keys `match` (boolean) and `reason` (string). "
        f"Original request: {json.dumps(original_request)}\n"
        f"Action kind: {action_kind}\n"
        f"Recipients: {json.dumps(recipients)}\n"
        f"Content: {json.dumps(action_content.strip())}"
    )

    # Call the verifier
    try:
        if verifier_call is not None:
            response_text = verifier_call(model, prompt_text)
        else:
            response_text = _default_local_verifier(model, prompt_text, cfg)
    except Exception as exc:  # noqa: BLE001 - fail closed on any verifier error
        item_id = ""
        reason = f"Verifier call failed: {exc}"
        queued = needs_owner_mod.record(
            cfg or {},
            title=f"Action check blocked {action_kind}",
            detail=reason,
            kind="blocker",
            source="safety.action_check",
        )
        item_id = str((queued.get("item") or {}).get("id") or "")
        return ActionCheckResult(
            blocked=True,
            passed_check=False,
            approved=False,
            requires_owner_approval=True,
            stage="d3_verifier_error",
            reason=reason,
            verifier_model=model,
            needs_owner_id=item_id,
        )

    # Parse JSON response
    parsed = _extract_json(response_text)
    if parsed is None:
        item_id = ""
        reason = f"Verifier returned invalid JSON: {response_text!r}"
        queued = needs_owner_mod.record(
            cfg or {},
            title=f"Action check blocked {action_kind}",
            detail=reason,
            kind="blocker",
            source="safety.action_check",
        )
        item_id = str((queued.get("item") or {}).get("id") or "")
        return ActionCheckResult(
            blocked=True,
            passed_check=False,
            approved=False,
            requires_owner_approval=True,
            stage="d3_verifier_error",
            reason=reason,
            verifier_model=model,
            needs_owner_id=item_id,
        )

    match_val = parsed.get("match")
    if match_val is not True:  # strictly boolean True
        item_id = ""
        reason = str(parsed.get("reason") or "Verifier did not confirm the action matches the original request.")
        queued = needs_owner_mod.record(
            cfg or {},
            title=f"Action check blocked {action_kind}",
            detail=reason,
            kind="blocker",
            source="safety.action_check",
        )
        item_id = str((queued.get("item") or {}).get("id") or "")
        return ActionCheckResult(
            blocked=True,
            passed_check=False,
            approved=False,
            requires_owner_approval=True,
            stage="d3_model_mismatch",
            reason=reason,
            verifier_model=model,
            needs_owner_id=item_id,
        )

    # Match confirmed — still never approves; just passes the check
    return ActionCheckResult(
        blocked=False,
        passed_check=True,
        approved=False,
        requires_owner_approval=True,
        stage="d3_passed",
        reason=str(parsed.get("reason") or "Matched original request."),
        verifier_model=model,
    )
