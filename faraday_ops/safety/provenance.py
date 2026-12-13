"""Data classification, source provenance, and cross-provider transfer policy."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CLASSIFICATIONS = ("public", "personal", "corporate", "restricted")
_CLASSIFICATION_RANK: dict[str, int] = {name: idx for idx, name in enumerate(CLASSIFICATIONS)}

TRUST_SOURCES = ("trusted", "user", "repository", "web", "enterprise")
DESTINATION_BOUNDARIES = ("local", "microsoft_365", "external_cloud", "remote_node")


@dataclass(frozen=True)
class SourceAttribution:
    """One attributed source backing a context item or synthesized answer."""

    source_uri: str
    display_name: str
    source_system: str
    attribution_kind: str = "citation"
    sensitivity_label: str = ""
    tenant_profile: str = ""
    web_grounding: bool = False
    retrieved_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_uri": self.source_uri,
            "display_name": self.display_name,
            "source_system": self.source_system,
            "attribution_kind": self.attribution_kind,
            "sensitivity_label": self.sensitivity_label,
            "tenant_profile": self.tenant_profile,
            "web_grounding": self.web_grounding,
            "retrieved_at": self.retrieved_at,
        }


@dataclass(frozen=True)
class ProvenanceRecord:
    """Immutable classification and derivation chain for a context item or artifact."""

    item_id: str
    classification: str
    trust: str
    sources: tuple[SourceAttribution, ...] = ()
    transforms: tuple[str, ...] = ()
    provider_id: str = ""
    provider_session_id: str = ""
    content_digest: str = ""
    declassified: bool = False

    def __post_init__(self) -> None:
        if not self.item_id:
            raise ValueError("item_id must be non-empty")
        if self.classification not in _CLASSIFICATION_RANK:
            raise ValueError(f"unknown classification: {self.classification!r}")
        if self.trust not in TRUST_SOURCES:
            raise ValueError(f"unknown trust source: {self.trust!r}")

    def derive(
        self,
        *,
        item_id: str,
        transform: str,
        provider_id: str = "",
        provider_session_id: str = "",
        content_digest: str = "",
        extra_sources: tuple[SourceAttribution, ...] = (),
        extra_classification: str = "public",
        declassify_to: str | None = None,
    ) -> ProvenanceRecord:
        """Create a child provenance record preserving sources and propagating taint."""
        if extra_classification not in _CLASSIFICATION_RANK:
            raise ValueError(f"unknown classification: {extra_classification!r}")

        merged_sources: list[SourceAttribution] = []
        seen: set[SourceAttribution] = set()
        for src in (*self.sources, *extra_sources):
            if src not in seen:
                seen.add(src)
                merged_sources.append(src)

        if declassify_to is not None:
            if declassify_to not in _CLASSIFICATION_RANK:
                raise ValueError(f"unknown classification: {declassify_to!r}")
            final_classification = declassify_to
            declassified = True
        else:
            higher = max(_CLASSIFICATION_RANK[self.classification], _CLASSIFICATION_RANK[extra_classification])
            final_classification = CLASSIFICATIONS[higher]
            declassified = self.declassified

        return ProvenanceRecord(
            item_id=item_id,
            classification=final_classification,
            trust=self.trust,
            sources=tuple(merged_sources),
            transforms=(*self.transforms, transform),
            provider_id=provider_id or self.provider_id,
            provider_session_id=provider_session_id or self.provider_session_id,
            content_digest=content_digest or self.content_digest,
            declassified=declassified,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "classification": self.classification,
            "trust": self.trust,
            "sources": [src.to_dict() for src in self.sources],
            "transforms": list(self.transforms),
            "provider_id": self.provider_id,
            "provider_session_id": self.provider_session_id,
            "content_digest": self.content_digest,
            "declassified": self.declassified,
        }


@dataclass(frozen=True)
class TransferDecision:
    """Result of evaluating whether a provenance record may cross a trust boundary."""

    allowed: bool
    reason: str
    classification: str
    boundary: str
    requires_approval: bool = False
    destination_id: str = ""


def _is_m365_source(source: SourceAttribution) -> bool:
    sys_name = source.source_system.strip().lower()
    return sys_name.startswith(("microsoft", "m365", "sharepoint"))


def check_transfer_policy(
    record: ProvenanceRecord,
    destination_boundary: str,
    *,
    destination_id: str = "",
    explicit_approval_digest: str = "",
    trusted_node_classifications: tuple[str, ...] = (),
) -> TransferDecision:
    """Enforce default-deny cross-boundary transfer rules for classified context items."""
    if destination_boundary not in DESTINATION_BOUNDARIES:
        return TransferDecision(
            allowed=False,
            reason="unknown destination boundary",
            classification=record.classification,
            boundary=destination_boundary,
            requires_approval=False,
            destination_id=destination_id,
        )

    cls = record.classification
    has_approval = bool(explicit_approval_digest and explicit_approval_digest.strip())

    if cls == "public":
        return TransferDecision(
            allowed=True,
            reason="public context allowed",
            classification=cls,
            boundary=destination_boundary,
            requires_approval=False,
            destination_id=destination_id,
        )

    if destination_boundary == "local":
        return TransferDecision(
            allowed=True,
            reason="local-first boundary allows authorized local context",
            classification=cls,
            boundary=destination_boundary,
            requires_approval=False,
            destination_id=destination_id,
        )

    if destination_boundary == "microsoft_365":
        if cls in ("personal", "corporate"):
            return TransferDecision(
                allowed=True,
                reason="within Microsoft 365 tenant boundary",
                classification=cls,
                boundary=destination_boundary,
                requires_approval=False,
                destination_id=destination_id,
            )
        # cls == "restricted"
        if any(_is_m365_source(src) for src in record.sources) or has_approval:
            return TransferDecision(
                allowed=True,
                reason="restricted item authorized within Microsoft 365 boundary",
                classification=cls,
                boundary=destination_boundary,
                requires_approval=False,
                destination_id=destination_id,
            )
        return TransferDecision(
            allowed=False,
            reason="restricted non-Microsoft item requires explicit approval for microsoft_365",
            classification=cls,
            boundary=destination_boundary,
            requires_approval=True,
            destination_id=destination_id,
        )

    if destination_boundary == "external_cloud":
        if has_approval:
            return TransferDecision(
                allowed=True,
                reason=f"explicit digest-bound approval granted for {cls} transfer",
                classification=cls,
                boundary=destination_boundary,
                requires_approval=False,
                destination_id=destination_id,
            )
        return TransferDecision(
            allowed=False,
            reason=f"{cls} data requires explicit approval before crossing external_cloud boundary",
            classification=cls,
            boundary=destination_boundary,
            requires_approval=True,
            destination_id=destination_id,
        )

    # destination_boundary == "remote_node"
    if cls in trusted_node_classifications and has_approval:
        return TransferDecision(
            allowed=True,
            reason=f"trusted remote node and explicit approval granted for {cls} transfer",
            classification=cls,
            boundary=destination_boundary,
            requires_approval=False,
            destination_id=destination_id,
        )
    return TransferDecision(
        allowed=False,
        reason=f"{cls} data denied for remote_node without node trust profile and explicit approval",
        classification=cls,
        boundary=destination_boundary,
        requires_approval=True,
        destination_id=destination_id,
    )
