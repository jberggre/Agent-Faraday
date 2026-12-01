from __future__ import annotations

import json

from faraday_ops.accounts import store
from faraday_ops import outbox_grants


def test_grants_start_off_and_tokens_are_separate_private_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    account = store.create_account(
        "microsoft",
        "Owner mail",
        ["mail"],
        {
            "client_id": "client-" + "id",
            "access_token": "read-" + "only",
            "refresh_token": "refresh-" + "token",
            "scope": "https://graph.microsoft.com/Mail.ReadBasic",
        },
    )

    assert outbox_grants.permissions(account["id"]) == {
        "read_one": False,
        "save_draft": False,
        "send": False,
    }

    def authorize(_account, permission, **_kwargs):
        assert permission == "send"
        return {
            "client_id": "mail-" + "client",
            "access_token": "send-" + "token",
            "refresh_token": "send-" + "refresh",
            "expires_at": 4_102_444_800,
            "scope": "https://graph.microsoft.com/Mail.Send",
        }

    monkeypatch.setattr(outbox_grants, "_authorize", authorize)
    outbox_grants.enable(account["id"], "send", from_address="owner@example.com")

    token_file = outbox_grants.grant_path(account["id"], "send")
    assert token_file.stat().st_mode & 0o777 == 0o600
    assert json.loads(token_file.read_text())["access_token"] == "send-" + "token"
    assert store.get_secret(account["id"])["access_token"] == "read-" + "only"
    assert outbox_grants.permissions(account["id"]) == {
        "read_one": False,
        "save_draft": False,
        "send": True,
    }

    outbox_grants.disable(account["id"], "send")
    assert not token_file.exists()
    assert outbox_grants.permissions(account["id"])["send"] is False


def test_google_permission_grant_requests_only_selected_scope(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    account = store.create_account(
        "google",
        "Owner mail",
        ["mail"],
        {
            "client": {
                "client_id": "client-" + "id",
                "client_secret": "secret-" + "value",
            },
            "token": {
                "access_token": "read-" + "only",
                "refresh_token": "refresh-" + "token",
                "scope": "https://www.googleapis.com/auth/gmail.metadata",
            },
        },
    )
    seen = []

    def authorize(_account, permission, **_kwargs):
        seen.append(permission)
        return {
            "client": {"client_id": "client-" + "id", "client_secret": "secret-" + "value"},
            "token": {
                "access_token": "compose-" + "token",
                "refresh_token": "compose-" + "refresh",
                "expires_at": 4_102_444_800,
                "scope": "https://www.googleapis.com/auth/gmail.compose",
            },
        }

    monkeypatch.setattr(outbox_grants, "_authorize", authorize)
    outbox_grants.enable(account["id"], "save_draft", from_address="owner@example.com")

    assert seen == ["save_draft"]
    assert store.get_secret(account["id"])["token"]["access_token"] == "read-" + "only"
    assert outbox_grants.permissions(account["id"])["save_draft"] is True


def test_provider_transport_is_disabled_until_its_own_grant(tmp_path, monkeypatch) -> None:
    from faraday_ops.outbox import Outbox, transports

    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    account = store.create_account(
        "microsoft",
        "Owner mail",
        ["mail"],
        {
            "client_id": "client-" + "id",
            "access_token": "read-" + "only",
            "refresh_token": "refresh-" + "token",
            "scope": "https://graph.microsoft.com/Mail.ReadBasic",
        },
    )
    outbox = Outbox(tmp_path / "outbox.db")
    outbox.add_smtp_account(
        "smtp",
        {"host": "smtp.example.com", "port": 465, "from_address": "owner@example.com"},
    )
    before = transports(outbox)
    assert before[account["id"]].can_send is False
    assert before[account["id"]].can_draft is False
    assert before["smtp"].can_send is False

    # OAuth token responses carry an access token, granted scope, expiry and refresh token.
    monkeypatch.setattr(
        outbox_grants,
        "_authorize",
        lambda _account, permission, **_kwargs: {
            "client_id": "client-" + "id",
            "access_token": "send-" + "token",
            "refresh_token": "send-" + "refresh",
            "expires_at": 4_102_444_800,
            "scope": "https://graph.microsoft.com/Mail.Send",
        },
    )
    outbox_grants.enable(account["id"], "send", from_address="owner@example.com")

    after = transports(outbox)
    assert after[account["id"]].can_send is True
    assert after[account["id"]].can_draft is False
    assert after["smtp"].can_send is False


def microsoft_account(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    return store.create_account("microsoft", "Work", ["mail"], {"client_id": "reader"})


def test_microsoft_mail_never_shares_the_readers_app(tmp_path, monkeypatch) -> None:
    """Every Microsoft token carries all the scopes its app was ever granted."""
    import pytest

    account = microsoft_account(tmp_path, monkeypatch)
    monkeypatch.setattr(outbox_grants.webbrowser, "open", lambda _url: False)  # never a real browser
    for client, why in (("", "of their own"), ("reader", "different app")):
        with pytest.raises(outbox_grants.GrantError, match=why):
            outbox_grants.enable(account["id"], "send", from_address="me@example.com", client_id=client)


def test_microsoft_scopes_may_add_up_among_mail_only() -> None:
    send = outbox_grants.MICROSOFT_SCOPES["send"]
    ok = outbox_grants._microsoft_scopes_ok
    assert ok("https://graph.microsoft.com/Mail.Send Mail.ReadWrite openid profile email", send)
    assert not ok("Mail.Send Calendars.ReadBasic", send)
    assert not ok("Mail.Send Files.ReadWrite.All", send)
    assert not ok("Mail.Read", send)


def test_mail_can_be_drafted_for_a_provider_account(tmp_path, monkeypatch) -> None:
    from faraday_ops.outbox import Outbox
    from faraday_ops.workbench import tools

    account = microsoft_account(tmp_path, monkeypatch)
    ctx = type("Ctx", (), {"run_id": "r", "private": False})()
    args = {"account": account["id"], "to": ["pat@example.com"], "subject": "s", "body": "b"}
    assert not tools._mail_draft(ctx, args).ok
    monkeypatch.setattr(outbox_grants, "_authorize", lambda *_a, **_k: {
        "client_id": "mail", "access_token": "a", "refresh_token": "r", "expires_at": 4_102_444_800, "scope": "Mail.Send",
    })
    import pytest

    with pytest.raises(outbox_grants.GrantError, match="--from"):
        outbox_grants.enable(account["id"], "send", client_id="mail")
    outbox_grants.enable(account["id"], "send", client_id="mail", from_address="me@example.com")
    assert tools._mail_draft(ctx, args).ok
    (draft,) = Outbox().list()
    assert draft.from_address == "me@example.com"
    outbox_grants.disable(account["id"], "send")
    assert not tools._mail_draft(ctx, args).ok
