"""Tests for route_explain: RouteExplanation, explain_route, and format_route_banner."""
from __future__ import annotations

from faraday_ops.safety.provenance import ProvenanceRecord, SourceAttribution
from faraday_ops.safety.route_explain import (
    RouteExplanation,
    explain_route,
    format_route_banner,
)


def test_explain_route_local_defaults_and_banner():
    exp = explain_route(
        route="local/ollama:qwen3.6",
        reason="sensitive corporate context stays local",
        data_boundary="local",
        mode="local",
        web_grounding=False,
    )
    assert isinstance(exp, RouteExplanation)
    assert exp.allowed is True
    assert exp.cross_provider_transfer is False
    banner = format_route_banner(exp)
    for label in (
        "Route:",
        "Reason:",
        "Data boundary:",
        "Mode:",
        "Web grounding:",
        "Cross-provider transfer:",
    ):
        assert label in banner
    assert "local/ollama:qwen3.6" in banner
    assert "Web grounding: disabled" in banner
    assert "Cross-provider transfer: no" in banner


def test_explain_route_with_provenance_cross_provider_blocked_and_approved():
    prov = ProvenanceRecord(
        item_id="sp-1",
        classification="corporate",
        trust="enterprise",
        sources=(
            SourceAttribution(
                source_uri="https://tenant.example/sites/eng/doc.docx",
                display_name="Architecture Spec",
                source_system="sharepoint",
            ),
        ),
        provider_id="m365_copilot",
    )

    blocked = explain_route(
        route="external_cloud/claude",
        data_boundary="external_cloud",
        mode="preview",
        web_grounding=True,
        provenance=prov,
        target_provider="anthropic",
    )
    assert blocked.allowed is False
    assert blocked.requires_approval is True
    assert blocked.cross_provider_transfer is True
    assert blocked.classification == "corporate"
    banner_blocked = format_route_banner(blocked)
    assert "Web grounding: enabled" in banner_blocked
    assert "Cross-provider transfer: yes (blocked: approval required)" in banner_blocked

    approved = explain_route(
        route="external_cloud/claude",
        reason="owner approved digest",
        data_boundary="external_cloud",
        mode="standard",
        web_grounding=False,
        provenance=prov,
        target_provider="anthropic",
        explicit_approval_digest="sha256:approved",
    )
    assert approved.allowed is True
    assert approved.requires_approval is False
    assert approved.cross_provider_transfer is True
    assert approved.to_dict()["target_provider"] == "anthropic"
    assert "Cross-provider transfer: yes (allowed)" in format_route_banner(approved)


def test_explain_route_within_m365_not_cross_provider():
    prov = ProvenanceRecord(
        item_id="m365-1",
        classification="corporate",
        trust="enterprise",
        sources=(
            SourceAttribution(
                source_uri="https://tenant.example/doc",
                display_name="Deck",
                source_system="sharepoint",
            ),
        ),
        provider_id="m365_copilot",
    )
    exp = explain_route(
        route="microsoft_365/copilot",
        data_boundary="microsoft_365",
        mode="preview",
        provenance=prov,
        target_provider="m365_copilot",
    )
    assert exp.allowed is True
    assert exp.cross_provider_transfer is False
