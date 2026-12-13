"""Deterministic unit tests for Microsoft 365 Copilot beta preview and direct Graph read connectors."""
from __future__ import annotations

import json

import pytest

from faraday_ops.accounts.microsoft_copilot import (
    API_VERSION,
    COPILOT_BASE_URL,
    PREVIEW,
    CopilotDisabledError,
    CopilotError,
    MicrosoftCopilotClient,
    parse_sse_events,
)
from faraday_ops.accounts.microsoft_graph import (
    GraphError,
    GraphRateLimitError,
    GraphScopeError,
    MicrosoftGraphConnector,
    validate_operation_scopes,
)


def _dyn_tok(tag: str = "demo") -> str:
    return "".join(["tok_", tag, "_value"])


def test_copilot_is_feature_gated_and_refuses_when_disabled():
    client = MicrosoftCopilotClient(access_token=_dyn_tok("copilot"))
    assert client.enabled is False
    assert client.api_version == API_VERSION == "beta"
    assert client.preview is PREVIEW is True

    with pytest.raises(CopilotDisabledError, match="disabled"):
        client.create_conversation()
    with pytest.raises(CopilotDisabledError, match="disabled"):
        client.chat("conv-1", "Summarize updates")
    with pytest.raises(CopilotDisabledError, match="disabled"):
        client.chat_stream("conv-1", "Summarize updates")

    with pytest.raises(CopilotError, match="beta"):
        MicrosoftCopilotClient(access_token=_dyn_tok("copilot"), enabled=True, api_version="v1.0")


def test_copilot_multi_turn_sync_chat_preserves_provenance_and_web_grounding():
    calls: list[tuple[str, dict, dict]] = []

    def fake_http(url: str, *, method: str, headers: dict, body: bytes, allow_post: bool):
        assert method == "POST"
        assert allow_post is True
        payload = json.loads(body.decode("utf-8"))
        calls.append((url, headers, payload))
        if url == COPILOT_BASE_URL:
            return 201, {}, json.dumps({
                "id": "conv-99",
                "createdDateTime": "2026-12-13T10:00:00Z",
            }).encode()
        return 200, {}, json.dumps({
            "id": "turn-1",
            "messages": [
                {"id": "u1", "role": "user", "text": "What is our Q4 launch plan?"},
                {
                    "id": "a1",
                    "role": "assistant",
                    "text": "Launch is scheduled for Jan 15.",
                    "createdDateTime": "2026-12-13T10:00:02Z",
                    "sensitivityLabel": {"displayName": "Confidential"},
                    "attributions": [
                        {
                            "attributionType": "citation",
                            "providerDisplayName": "Q4 Launch Plan.docx",
                            "seeMoreWebUrl": "https://tenant.example/sites/eng/q4-plan",
                            "attributionSource": "sharepoint",
                        }
                    ],
                },
            ],
        }).encode()

    client = MicrosoftCopilotClient(
        access_token=_dyn_tok("copilot"),
        enabled=True,
        tenant_profile="contoso-corp",
        http_call=fake_http,
    )
    conv = client.create_conversation()
    assert conv.conversation_id == "conv-99"
    assert conv.api_version == "beta"
    assert conv.preview is True

    turn1 = client.chat(conv.conversation_id, "What is our Q4 launch plan?")
    assert turn1.web_grounding is False
    assert calls[1][2]["contextualResources"]["webContext"]["isWebEnabled"] is False
    assert turn1.text == "Launch is scheduled for Jan 15."
    assert turn1.sensitivity_label == "Confidential"
    assert turn1.tenant_profile == "contoso-corp"
    assert len(turn1.citations) == 1
    assert turn1.citations[0].source_uri == "https://tenant.example/sites/eng/q4-plan"
    assert turn1.citations[0].sensitivity_label == "Confidential"
    assert turn1.citations[0].tenant_profile == "contoso-corp"
    assert turn1.provenance is not None
    assert turn1.provenance.classification == "corporate"
    assert turn1.provenance.trust == "enterprise"
    assert turn1.provenance.provider_session_id == "conv-99"

    turn2 = client.chat(conv.conversation_id, "Check public competitors", web_grounding=True)
    assert turn2.web_grounding is True
    assert calls[2][2]["contextualResources"]["webContext"]["isWebEnabled"] is True
    assert turn2.citations[0].web_grounding is True


def test_copilot_sse_stream_parser_and_chat_stream():
    sse_raw = (
        ": keepalive\n\n"
        "event: delta\n"
        "id: 1\n"
        'data: {"id": "turn-s1", "delta": "Hello "}\n\n'
        "event: delta\n"
        "id: 2\n"
        'data: {"id": "turn-s1", "delta": "world", "sensitivityLabel": {"name": "Internal"}, '
        '"annotations": [{"title": "Spec", "url": "https://tenant.example/spec", "sourceSystem": "sharepoint"}]}\n\n'
        "data: [DONE]\n\n"
    )
    parsed = parse_sse_events(sse_raw)
    assert len(parsed) == 3
    assert parsed[0]["event"] == "delta"
    assert parsed[2]["done"] is True

    client = MicrosoftCopilotClient(
        access_token=_dyn_tok("stream"),
        enabled=True,
        tenant_profile="corp-eu",
        stream_call=lambda url, **_kw: [sse_raw.encode("utf-8")],
    )
    res = client.chat_stream("conv-stream", "Greet me", web_grounding=False)
    assert res.text == "Hello world"
    assert res.sensitivity_label == "Internal"
    assert res.citations[0].display_name == "Spec"
    assert res.citations[0].tenant_profile == "corp-eu"
    assert res.provenance is not None
    assert res.provenance.classification == "corporate"
    assert res.provenance.trust == "enterprise"


def test_graph_scope_separation_refuses_mail_send_and_cross_operation_grants():
    # Mail.Send and write scopes are always refused.
    for bad in ("Mail.Send", "https://graph.microsoft.com/Mail.Send", "Files.ReadWrite.All"):
        with pytest.raises(GraphScopeError):
            validate_operation_scopes(["Mail.ReadBasic", bad], "mail")

    # Cross-operation scopes are rejected.
    with pytest.raises(GraphScopeError):
        validate_operation_scopes(["Files.Read.All"], "mail")
    with pytest.raises(GraphScopeError):
        validate_operation_scopes(["Mail.ReadBasic"], "sharepoint")
    with pytest.raises(GraphScopeError):
        validate_operation_scopes(["Mail.ReadBasic"], "teams")

    assert validate_operation_scopes(["Mail.ReadBasic"], "mail") == (
        "https://graph.microsoft.com/Mail.ReadBasic",
    )
    assert validate_operation_scopes(["Files.Read.All", "Sites.Read.All"], "sharepoint") == (
        "https://graph.microsoft.com/Files.Read.All",
        "https://graph.microsoft.com/Sites.Read.All",
    )
    assert validate_operation_scopes(["ChannelMessage.Read.All"], "teams") == (
        "https://graph.microsoft.com/ChannelMessage.Read.All",
    )


def test_graph_sharepoint_pagination_bounded_and_untrusted_nextlink_rejected():
    pages = {
        "https://graph.microsoft.com/v1.0/sites/site-1/drive/root/children": {
            "value": [{"id": "f1", "name": "Doc1.docx", "webUrl": "https://tenant.example/f1", "size": 100}],
            "@odata.nextLink": "https://graph.microsoft.com/v1.0/sites/site-1/drive/root/children?page=2",
        },
        "https://graph.microsoft.com/v1.0/sites/site-1/drive/root/children?page=2": {
            "value": [{"id": "f2", "name": "Doc2.docx", "webUrl": "https://tenant.example/f2", "size": 200}],
            "@odata.nextLink": "https://graph.microsoft.com/v1.0/sites/site-1/drive/root/children?page=3",
        },
    }

    connector = MicrosoftGraphConnector(
        access_token=_dyn_tok("graph"),
        tenant_profile="corp",
        http_call=lambda url, **_kw: (200, {}, json.dumps(pages[url]).encode()),
    )
    res = connector.read_sharepoint_files(site_id="site-1", max_pages=2)
    assert res.pages_fetched == 2
    assert res.truncated is True
    assert [item["name"] for item in res.items] == ["Doc1.docx", "Doc2.docx"]
    assert res.provenance.classification == "corporate"
    assert res.provenance.trust == "enterprise"
    assert len(res.provenance.sources) == 2

    # Untrusted @odata.nextLink host must be refused.
    bad_connector = MicrosoftGraphConnector(
        access_token=_dyn_tok("graph"),
        http_call=lambda _url, **_kw: (
            200,
            {},
            json.dumps({
                "value": [],
                "@odata.nextLink": "https://evil.example/steal",
            }).encode(),
        ),
    )
    with pytest.raises(GraphError, match="nextLink"):
        bad_connector.read_sharepoint_files(max_pages=2)


def test_graph_429_retry_after_and_mail_teams_connectors():
    attempts = {"mail": 0}
    sleeps: list[float] = []

    def fake_http(url: str, *, method: str, headers: dict):
        assert method == "GET"
        if "/mailFolders/" in url:
            attempts["mail"] += 1
            if attempts["mail"] <= 2:
                return 429, {"Retry-After": "2"}, b""
            return 200, {}, json.dumps({
                "value": [{
                    "id": "m1",
                    "subject": "Weekly Sync",
                    "from": {"emailAddress": {"name": "Alice", "address": "alice@example.com"}},
                    "receivedDateTime": "2026-12-13T09:00:00Z",
                    "webLink": "https://outlook.office.com/mail/m1",
                    "sensitivity": "confidential",
                }]
            }).encode()
        return 200, {}, json.dumps({
            "value": [{
                "id": "tm1",
                "subject": "Build status",
                "body": {"content": "<p>All <b>green</b></p>"},
                "from": {"user": {"displayName": "Bob"}},
                "createdDateTime": "2026-12-13T09:05:00Z",
                "webUrl": "https://teams.microsoft.com/l/message/tm1",
            }]
        }).encode()

    connector = MicrosoftGraphConnector(
        access_token=_dyn_tok("graph"),
        tenant_profile="corp",
        http_call=fake_http,
        sleep_fn=sleeps.append,
        max_retries=2,
    )
    mail_res = connector.read_mail_messages(unread_only=True)
    assert sleeps == [2.0, 2.0]
    assert mail_res.retries_used == 2
    assert mail_res.items[0]["from_address"] == "alice@example.com"
    assert mail_res.provenance.classification == "corporate"
    assert mail_res.provenance.sources[0].source_system == "microsoft_mail"

    teams_res = connector.read_teams_messages(team_id="t1", channel_id="c1")
    assert teams_res.items[0]["content"] == "All green"
    assert teams_res.provenance.sources[0].source_system == "microsoft_teams"

    # Exhausted 429 raises GraphRateLimitError.
    limited = MicrosoftGraphConnector(
        access_token=_dyn_tok("graph"),
        http_call=lambda _u, **_kw: (429, {"Retry-After": "1"}, b""),
        sleep_fn=lambda _d: None,
        max_retries=1,
    )
    with pytest.raises(GraphRateLimitError):
        limited.read_mail_messages()
