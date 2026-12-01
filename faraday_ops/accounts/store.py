"""Private, atomic local storage for connected accounts."""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
from datetime import datetime
from typing import Any

from .. import paths

READS = frozenset({"calendar", "tasks", "mail"})
PROVIDERS = frozenset({"google", "microsoft", "imap", "ics", "caldav"})
MAX_ACCOUNTS = 20


class AccountError(RuntimeError):
    """A safe account-storage error."""


def _accounts_dir(*, create: bool) -> Path:
    root = paths.home()
    if root.is_symlink():
        raise AccountError("Account storage is not a regular directory.")
    if root.exists() and not root.is_dir():
        raise AccountError("Account storage is not a regular directory.")
    folder = root / "accounts"
    if folder.is_symlink():
        raise AccountError("Account storage is not a regular directory.")
    if create:
        try:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            folder.mkdir(mode=0o700, exist_ok=True)
            folder.chmod(0o700)
        except OSError:
            raise AccountError("Account storage could not be secured.") from None
    if folder.exists() and not folder.is_dir():
        raise AccountError("Account storage is not a regular directory.")
    if folder.exists():
        try:
            if stat.S_IMODE(folder.stat().st_mode) != 0o700:
                raise AccountError("Account storage permissions are not private.")
        except OSError:
            raise AccountError("Account storage could not be inspected.") from None
    return folder


def _read_json(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise AccountError("Account data could not be read.")
    try:
        if path.parent.parent.name == "accounts":
            if stat.S_IMODE(path.stat().st_mode) != 0o600:
                raise AccountError("Account data permissions are not private.")
        value = json.loads(path.read_text(encoding="utf-8"))
    except AccountError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise AccountError("Account data could not be read.") from None
    if not isinstance(value, dict):
        raise AccountError("Account data could not be read.")
    return value


def _write_json(path: Path, value: dict[str, Any]) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise AccountError("Account data could not be saved.")
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)
        fd, temporary = tempfile.mkstemp(prefix=".account-", dir=path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream, separators=(",", ":"), ensure_ascii=True)
                stream.flush()
                os.fsync(stream.fileno())
            if path.is_symlink():
                raise OSError("symlink refused")
            os.replace(temporary, path)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise AccountError("Account data could not be saved.") from None


def _legacy_google() -> dict[str, Any] | None:
    folder = paths.home() / "google"
    if folder.is_symlink() or not folder.is_dir():
        return None
    client_file = folder / "client.json"
    token_file = folder / "token.json"
    if (
        client_file.is_symlink()
        or not client_file.is_file()
        or token_file.is_symlink()
        or not token_file.is_file()
    ):
        return None
    try:
        client = _read_json(client_file)
        token = _read_json(token_file)
    except AccountError:
        return None
    if not all(
        isinstance(client.get(name), str) and client[name]
        for name in ("client_id", "client_secret")
    ):
        return None
    scopes = str(token.get("scope", "")).split()
    reads = []
    if "https://www.googleapis.com/auth/calendar.events.readonly" in scopes:
        reads.append("calendar")
    if "https://www.googleapis.com/auth/tasks.readonly" in scopes:
        reads.append("tasks")
    if "https://www.googleapis.com/auth/gmail.metadata" in scopes:
        reads.append("mail")
    if not reads:
        return None
    return {
        "id": "google-legacy",
        "provider": "google",
        "label": "Google",
        "reads": reads,
        "created_at": "",
    }


def _read_account(entry: Path) -> dict[str, Any]:
    if entry.is_symlink() or not entry.is_dir():
        raise AccountError("Account data could not be read.")
    try:
        if stat.S_IMODE(entry.stat().st_mode) != 0o700:
            raise AccountError("Account directory permissions are not private.")
    except OSError:
        raise AccountError("Account data could not be read.") from None
    data = _read_json(entry / "account.json")
    reads, label = data.get("reads"), data.get("label")
    if (
        set(data) != {"id", "provider", "label", "reads", "created_at"}
        or data["id"] != entry.name
        or data["provider"] not in PROVIDERS
        or not isinstance(label, str)
        or not 1 <= len(label) <= 60
        or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in label)
        or not isinstance(reads, list)
        or not reads
        or any(not isinstance(read, str) or read not in READS for read in reads)
        or not isinstance(data["created_at"], str)
    ):
        raise AccountError("Account data could not be read.")
    return dict(data)


def scan() -> tuple[list[dict[str, Any]], list[str]]:
    """(accounts, problems). A damaged one is named and never hides the others."""
    folder = _accounts_dir(create=False)
    found: list[dict[str, Any]] = []
    problems: list[str] = []
    if folder.exists():
        try:
            entries = sorted(folder.iterdir(), key=lambda entry: entry.name)
        except OSError:
            raise AccountError("Account data could not be read.") from None
        for entry in entries:
            try:
                found.append(_read_account(entry))
            except (AccountError, TypeError) as exc:
                problems.append(f"{entry.name[:40]}: {exc}" if isinstance(exc, AccountError) else entry.name[:40])
    legacy = _legacy_google()
    if legacy:
        found.append(legacy)
    return found, problems


def list_accounts() -> list[dict[str, Any]]:
    return scan()[0]


def get_account(account_id: str) -> dict[str, Any]:
    for account in list_accounts():
        if account["id"] == account_id:
            return account
    raise AccountError("Account was not found.")


def get_secret(account_id: str) -> dict[str, Any]:
    account = get_account(account_id)
    if account["id"] == "google-legacy":
        from .google import _google_dir, _read_json as google_read_json

        folder = _google_dir(create=False)
        return {
            "client": google_read_json(folder / "client.json"),
            "token": google_read_json(folder / "token.json"),
        }
    return _read_json(_accounts_dir(create=False) / account_id / "secret.json")


def create_account(
    provider: str,
    label: str,
    reads: list[str] | tuple[str, ...],
    secret: dict[str, Any],
    *,
    now: str | None = None,
) -> dict[str, Any]:
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise AccountError("Unsupported account provider.")
    if (
        not isinstance(label, str)
        or not label.strip()
        or len(label) > 60
        or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in label)
    ):
        raise AccountError("Account label must be 1 to 60 characters.")
    if (
        not isinstance(reads, (list, tuple))
        or not reads
        or any(not isinstance(read, str) or read not in READS for read in reads)
    ):
        raise AccountError("Account read permissions are invalid.")
    if not isinstance(secret, dict):
        raise AccountError("Account secret data is invalid.")
    accounts = list_accounts()
    # A damaged one still takes a place.
    if len(accounts) + len(scan()[1]) >= MAX_ACCOUNTS:
        raise AccountError("At most 20 accounts may be connected.")
    folder = _accounts_dir(create=True)
    account_id = secrets.token_hex(16)
    record = {
        "id": account_id,
        "provider": provider,
        "label": label.strip(),
        "reads": list(dict.fromkeys(reads)),
        "created_at": now or datetime.now().astimezone().isoformat(),
    }
    account_folder = folder / account_id
    try:
        account_folder.mkdir(mode=0o700)
        account_folder.chmod(0o700)
    except OSError:
        raise AccountError("Account could not be created.") from None
    try:
        _write_json(account_folder / "account.json", record)
        _write_json(account_folder / "secret.json", secret)
    except AccountError:
        try:
            for name in ("account.json", "secret.json"):
                (account_folder / name).unlink(missing_ok=True)
            account_folder.rmdir()
        except OSError:
            raise AccountError("Account could not be created.") from None
        raise
    return record


def save_secret(account_id: str, secret: dict[str, Any]) -> None:
    account = get_account(account_id)
    if account["id"] == "google-legacy":
        raise AccountError("Legacy account secrets cannot be updated here.")
    _write_json(_accounts_dir(create=False) / account_id / "secret.json", secret)


def remove_account(account_id: str) -> dict[str, Any]:
    account = get_account(account_id)
    if account["id"] == "google-legacy":
        raise AccountError("Disconnect the legacy Google account with faraday google disconnect.")
    folder = _accounts_dir(create=False) / account_id
    try:
        for name in ("account.json", "secret.json"):
            path = folder / name
            if path.is_symlink():
                raise AccountError("Account data could not be removed.")
            path.unlink(missing_ok=True)
        folder.rmdir()
    except AccountError:
        raise
    except OSError:
        raise AccountError("Account data could not be removed.") from None
    return {"removed": account_id}
