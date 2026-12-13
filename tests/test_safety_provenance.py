"""Tests for data classification, provenance chains, and cross-provider transfer policy."""
from __future__ import annotations

import pytest

from faraday_ops.safety.provenance import (
    CLASSIFICATIONS,
    DESTINATION_BOUNDARIES,
    ProvenanceRecord,
    SourceAttribution,
    check_transfer_policy,
)


def _source(system: str = "sharepoint", uri: str = "https://tenant.example/doc/1") -> SourceAttribution:
    return SourceAttribution(
        source_uri=uri,
        display_name="Project Plan",
        source_system=system,
        attribution_kind="citation",
        sensitivity_label="Confidential",
        tenant_profile="corp",
    )


def test_derive_preserves_sources_transforms_and_max_classification():
    src1 = _source("sharepoint", "https://tenant.example/doc/1")
    src2 = _source("local_git", "file:///repo/main.py")

    parent = ProvenanceRecord(
        item_id="item-1",
        classification="corporate",
        trust="enterprise",
        sources=(src1,),
        transforms=("m365.copilot.retrieve",),
        provider_id="m365_copilot",
        provider_session_id="conv-1",
        content_digest="abc123",
    )

    # Merging lower classification keeps parent's corporate level; duplicate source deduplicated.
    child = parent.derive(
        item_id="item-2",
        transform="local.summarize",
        provider_id="ollama",
        extra_sources=(src1, src2),
        extra_classification="personal",
    )
    assert child.classification == "corporate"
    assert child.sources == (src1, src2)
    assert child.transforms == ("m365.copilot.retrieve", "local.summarize")
    assert child.provider_id == "ollama"
    assert child.provider_session_id == "conv-1"
    assert child.declassified is False

    # Merging higher classification escalates to restricted.
    escalated = child.derive(
        item_id="item-3",
        transform="attach.secret",
        extra_classification="restricted",
    )
    assert escalated.classification == "restricted"

    # Explicit declassification lowers level and records declassified=True.
    declassified = escalated.derive(
        item_id="item-4",
        transform="owner.redact_summary",
        declassify_to="personal",
    )
    assert declassified.classification == "personal"
    assert declassified.declassified is True
    assert declassified.to_dict()["sources"][0]["sensitivity_label"] == "Confidential"


def test_invalid_classification_or_trust_rejected():
    with pytest.raises(ValueError, match="classification"):
        ProvenanceRecord(item_id="x", classification="top_secret", trust="user")
    with pytest.raises(ValueError, match="trust"):
        ProvenanceRecord(item_id="x", classification="public", trust="unknown")


def test_unknown_destination_boundary_fails_closed():
    rec = ProvenanceRecord(item_id="x", classification="public", trust="user")
    decision = check_transfer_policy(rec, "internet")
    assert decision.allowed is False
    assert decision.requires_approval is False


@pytest.mark.parametrize("classification", CLASSIFICATIONS)
@pytest.mark.parametrize("boundary", DESTINATION_BOUNDARIES)
def test_transfer_policy_matrix_without_approval(classification: str, boundary: str):
    m365_rec = ProvenanceRecord(
        item_id="doc-m365",
        classification=classification,
        trust="enterprise",
        sources=(_source("sharepoint"),),
    )
    decision = check_transfer_policy(m365_rec, boundary)
    if classification == "public" or boundary == "local":
        assert decision.allowed is True
    elif boundary == "microsoft_365":
        assert decision.allowed is True
    else:
        assert decision.allowed is False
        assert decision.requires_approval is True


def test_restricted_non_m365_requires_approval_for_microsoft_365():
    local_restricted = ProvenanceRecord(
        item_id="local-key",
        classification="restricted",
        trust="user",
        sources=(_source("local_filesystem", "file:///secrets.env"),),
    )
    denied = check_transfer_policy(local_restricted, "microsoft_365")
    assert denied.allowed is False
    assert denied.requires_approval is True

    approved = check_transfer_policy(
        local_restricted,
        "microsoft_365",
        explicit_approval_digest="deadbeef",
    )
    assert approved.allowed is True


def test_external_cloud_and_remote_node_approval_rules():
    corp = ProvenanceRecord(item_id="c1", classification="corporate", trust="enterprise")

    # External cloud denies corporate without explicit approval digest, allows with it.
    assert check_transfer_policy(corp, "external_cloud").allowed is False
    assert (
        check_transfer_policy(corp, "external_cloud", explicit_approval_digest="sha256:1234").allowed
        is True
    )

    # Remote node requires BOTH matching trusted_node_classifications AND explicit approval digest.
    assert check_transfer_policy(corp, "remote_node", explicit_approval_digest="sha256:1234").allowed is False
    assert (
        check_transfer_policy(
            corp,
            "remote_node",
            trusted_node_classifications=("personal", "corporate"),
        ).allowed
        is False
    )
    assert (
        check_transfer_policy(
            corp,
            "remote_node",
            destination_id="mac-mini-1",
            explicit_approval_digest="sha256:1234",
            trusted_node_classifications=("personal", "corporate"),
        ).allowed
        is True
    )
