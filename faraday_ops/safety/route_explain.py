"""Route explanation and user-facing route banner formatting."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from faraday_ops.safety.provenance import (
    DESTINATION_BOUNDARIES,
    ProvenanceRecord,
    TransferDecision,
    check_transfer_policy,
)


@dataclass(frozen=True)
class RouteExplanation:
    """Structured explanation for why a route and trust boundary were chosen."""

    route: str
    reason: str
    data_boundary: str
    mode: str
    web_grounding: bool = False
    cross_provider_transfer: bool = False
    classification: str = "public"
    allowed: bool = True
    requires_approval: bool = False
    destination_id: str = ""
    source_provider: str = ""
    target_provider: str = ""
    transfer_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize explanation fields into a JSON-safe dict."""
        return {
            "route": self.route,
            "reason": self.reason,
            "data_boundary": self.data_boundary,
            "mode": self.mode,
            "web_grounding": self.web_grounding,
            "cross_provider_transfer": self.cross_provider_transfer,
            "classification": self.classification,
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "destination_id": self.destination_id,
            "source_provider": self.source_provider,
            "target_provider": self.target_provider,
            "transfer_reason": self.transfer_reason,
        }


def _infer_cross_provider(
    *,
    route: str,
    data_boundary: str,
    provenance: ProvenanceRecord | None,
    source_provider: str,
    target_provider: str,
) -> bool:
    src = (source_provider or (provenance.provider_id if provenance else "")).strip().lower()
    tgt = target_provider.strip().lower()
    if src and tgt:
        return src != tgt
    if provenance is not None:
        if data_boundary in ("external_cloud", "remote_node") and (src or provenance.sources):
            return True
        if data_boundary == "microsoft_365":
            has_non_m365 = any(
                not s.source_system.strip().lower().startswith(("microsoft", "m365", "sharepoint"))
                for s in provenance.sources
            )
            if has_non_m365 or (src and not src.startswith(("m365", "microsoft"))):
                return True
        if src and route and src not in route.lower():
            return True
    return False


def explain_route(
    *,
    route: str,
    reason: str = "",
    data_boundary: str = "local",
    mode: str = "standard",
    web_grounding: bool = False,
    provenance: ProvenanceRecord | None = None,
    source_provider: str = "",
    target_provider: str = "",
    destination_id: str = "",
    explicit_approval_digest: str = "",
    trusted_node_classifications: tuple[str, ...] = (),
    cross_provider_transfer: bool | None = None,
) -> RouteExplanation:
    """Build a RouteExplanation, optionally evaluating provenance transfer policy."""
    src_prov = source_provider or (provenance.provider_id if provenance else "")
    is_cross = (
        bool(cross_provider_transfer)
        if cross_provider_transfer is not None
        else _infer_cross_provider(
            route=route,
            data_boundary=data_boundary,
            provenance=provenance,
            source_provider=src_prov,
            target_provider=target_provider,
        )
    )

    if provenance is not None:
        decision: TransferDecision = check_transfer_policy(
            provenance,
            data_boundary,
            destination_id=destination_id,
            explicit_approval_digest=explicit_approval_digest,
            trusted_node_classifications=trusted_node_classifications,
        )
        return RouteExplanation(
            route=route,
            reason=reason or decision.reason,
            data_boundary=data_boundary,
            mode=mode,
            web_grounding=bool(web_grounding),
            cross_provider_transfer=is_cross,
            classification=provenance.classification,
            allowed=decision.allowed,
            requires_approval=decision.requires_approval,
            destination_id=destination_id,
            source_provider=src_prov,
            target_provider=target_provider,
            transfer_reason=decision.reason,
        )

    valid_boundary = data_boundary in DESTINATION_BOUNDARIES
    fallback_reason = (
        f"route {route} selected within {data_boundary} boundary"
        if valid_boundary
        else "unknown destination boundary"
    )
    return RouteExplanation(
        route=route,
        reason=reason or fallback_reason,
        data_boundary=data_boundary,
        mode=mode,
        web_grounding=bool(web_grounding),
        cross_provider_transfer=is_cross,
        classification="public",
        allowed=valid_boundary,
        requires_approval=False,
        destination_id=destination_id,
        source_provider=src_prov,
        target_provider=target_provider,
        transfer_reason="" if valid_boundary else "unknown destination boundary",
    )


def format_route_banner(explanation: RouteExplanation) -> str:
    """Render a concise multi-line banner summarizing route and trust decisions."""
    web = "enabled" if explanation.web_grounding else "disabled"
    if explanation.cross_provider_transfer:
        if explanation.allowed:
            transfer = "yes (allowed)"
        elif explanation.requires_approval:
            transfer = "yes (blocked: approval required)"
        else:
            transfer = "yes (blocked)"
    else:
        transfer = "no" if explanation.allowed else "no (blocked)"

    lines = [
        f"Route: {explanation.route}",
        f"Reason: {explanation.reason}",
        f"Data boundary: {explanation.data_boundary}",
        f"Mode: {explanation.mode}",
        f"Web grounding: {web}",
        f"Cross-provider transfer: {transfer}",
    ]
    return "\n".join(lines)
