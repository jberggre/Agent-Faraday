from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.accounts import store


@pytest.fixture
def account_home(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "home"
    monkeypatch.setenv("FARADAY_HOME", str(root))
    return root


def test_account_store_is_private_and_never_follows_symlinks(account_home, tmp_path):
    account = store.create_account(
        "imap", "My inbox", ["mail"], {"password": "do" + "not-print"}
    )
    folder = account_home / "accounts" / account["id"]
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "account.json").stat().st_mode & 0o777 == 0o600
    assert (folder / "secret.json").stat().st_mode & 0o777 == 0o600
    assert "password" not in json.dumps(account)
    assert store.list_accounts()[0]["label"] == "My inbox"

    outside = tmp_path / "outside"
    outside.mkdir()
    link = account_home / "accounts" / "bad"
    link.symlink_to(outside, target_is_directory=True)
    found, problems = store.scan()
    assert [row["label"] for row in found] == ["My inbox"]
    assert len(problems) == 1 and problems[0].startswith("bad")
    assert list(outside.iterdir()) == []


def test_account_store_validates_limits_and_legacy_google_is_visible(account_home):
    (account_home / "google").mkdir(parents=True)
    (account_home / "google" / "client.json").write_text(
        json.dumps({"client_id": "id", "client_secret": "cl" + "ient"})
    )
    (account_home / "google" / "token.json").write_text(
        json.dumps({
            "scope": "https://www.googleapis.com/auth/calendar.events.readonly "
            "https://www.googleapis.com/auth/tasks.readonly "
            "https://www.googleapis.com/auth/gmail.metadata"
        })
    )
    legacy = store.list_accounts()
    assert len(legacy) == 1
    assert legacy[0]["provider"] == "google"

    with pytest.raises(store.AccountError):
        store.create_account("imap", "x" * 61, ["mail"], {})
    with pytest.raises(store.AccountError):
        store.create_account("imap", "bad", ["files"], {})


def test_account_store_caps_connections_and_removes_only_local_data(account_home):
    accounts = [
        store.create_account("imap", f"inbox {index}", ["mail"], {"password": str(index)})
        for index in range(20)
    ]
    with pytest.raises(store.AccountError):
        store.create_account("imap", "extra", ["mail"], {"password": "x"})
    store.remove_account(accounts[0]["id"])
    assert len(store.list_accounts()) == 19


def test_secret_symlinks_and_insecure_modes_are_refused(account_home, tmp_path):
    account = store.create_account(
        "imap", "Inbox", ["mail"], {"password": "no" + "-leak"}
    )
    folder = account_home / "accounts" / account["id"]
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"password": "no" + "-leak"}))
    (folder / "secret.json").unlink()
    (folder / "secret.json").symlink_to(outside)
    with pytest.raises(store.AccountError):
        store.get_secret(account["id"])
    (folder / "secret.json").unlink()
    store._write_json(folder / "secret.json", {"password": "no" + "-leak"})
    (folder / "account.json").chmod(0o644)
    found, problems = store.scan()
    assert found == [] and len(problems) == 1
    with pytest.raises(store.AccountError):
        store.get_secret(account["id"])


def test_atomic_writer_rejects_file_symlink_and_replaces_safely(account_home, tmp_path):
    target = tmp_path / "secret.json"
    target.write_text("untouched")
    link = account_home / "point"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    with pytest.raises(store.AccountError):
        store._write_json(link, {"token": "private"})
    assert target.read_text() == "untouched"
