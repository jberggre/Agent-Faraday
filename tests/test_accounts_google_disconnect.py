"""Tests for refusing legacy Google disconnect before revoking tokens upstream."""

from __future__ import annotations

import pytest

from faraday_ops.accounts import google, store


def test_disconnect_account_refuses_legacy_without_revoking_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []

    monkeypatch.setattr(
        store,
        "get_account",
        lambda account_id: {"id": account_id, "provider": "google", "label": "Google"},
    )
    monkeypatch.setattr(
        store,
        "get_secret",
        lambda _account_id: {"token": {"refresh_token": "secret-refresh-token"}},
    )
    monkeypatch.setattr(
        google,
        "_open_bytes",
        lambda request, timeout=0: calls.append((request, timeout)) or b"",
    )

    with pytest.raises(google.GoogleError, match="faraday google disconnect"):
        google.disconnect_account("google-legacy")

    assert calls == []


def test_disconnect_account_refuses_flagged_legacy_without_revoking_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []

    monkeypatch.setattr(
        store,
        "get_account",
        lambda account_id: {"id": account_id, "provider": "google", "_legacy": True},
    )
    monkeypatch.setattr(
        google,
        "_open_bytes",
        lambda request, timeout=0: calls.append((request, timeout)) or b"",
    )

    with pytest.raises(google.GoogleError, match="faraday google disconnect"):
        google.disconnect_account("some-id")

    assert calls == []
