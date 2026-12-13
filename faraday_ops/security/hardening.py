"""Security hardening: SecretBroker, EncryptedSessionStore, NodeTrustProfile, and ChainedAuditLog."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from faraday_ops import fsutil
from faraday_ops.safety.provenance import CLASSIFICATIONS

GENESIS_HASH = "0" * 64
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1

_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(?:token|secret|passw(?:or)?d|api[_-]?key|authorization|credential|private[_-]?key|master[_-]?key|bearer)(?:$|_)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE_RE = re.compile(
    r"(?:Bearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
    re.IGNORECASE,
)


class SecretError(RuntimeError):
    """Base error for SecretBroker operations."""


class SecretIntegrityError(SecretError):
    """Raised when an encrypted store fails authentication or permission checks."""


class SessionStoreError(RuntimeError):
    """Raised when EncryptedSessionStore operations fail."""


class AuditLogError(RuntimeError):
    """Raised when ChainedAuditLog detects corruption or invalid entries."""


def _ensure_private_dir(folder: Path) -> None:
    if folder.is_symlink():
        raise SecretIntegrityError("Security storage directory cannot be a symlink.")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)


def _check_private_file(path: Path) -> None:
    if path.is_symlink():
        raise SecretIntegrityError("Security storage file cannot be a symlink.")
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode != 0o600:
            raise SecretIntegrityError(f"Insecure file mode {oct(mode)} on {path.name}; expected 0o600.")


def _derive_keys(master_bytes: bytes, salt: bytes) -> tuple[bytes, bytes]:
    derived = hashlib.scrypt(
        master_bytes,
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=64,
    )
    return derived[:32], derived[32:]


def _xor_stream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        chunk_len = min(len(block), len(data) - offset)
        for idx in range(chunk_len):
            out[offset + idx] = data[offset + idx] ^ block[idx]
        offset += chunk_len
        counter += 1
    return bytes(out)


def _seal_bytes(master_bytes: bytes, plaintext: bytes, *, aad: bytes = b"") -> dict[str, Any]:
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = _derive_keys(master_bytes, salt)
    ciphertext = _xor_stream(enc_key, nonce, plaintext)
    mac_input = aad + b"|" + salt + nonce + ciphertext
    tag = hmac.new(mac_key, mac_input, hashlib.sha256).digest()
    return {
        "v": 1,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ciphertext).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
    }


def _unseal_bytes(master_bytes: bytes, envelope: dict[str, Any], *, aad: bytes = b"") -> bytes:
    if not isinstance(envelope, dict) or envelope.get("v") != 1:
        raise SecretIntegrityError("Unsupported encrypted envelope version.")
    try:
        salt = base64.b64decode(str(envelope["salt"]), validate=True)
        nonce = base64.b64decode(str(envelope["nonce"]), validate=True)
        ciphertext = base64.b64decode(str(envelope["ct"]), validate=True)
        tag = base64.b64decode(str(envelope["tag"]), validate=True)
    except (KeyError, ValueError) as exc:
        raise SecretIntegrityError("Corrupted encrypted envelope fields.") from exc

    enc_key, mac_key = _derive_keys(master_bytes, salt)
    mac_input = aad + b"|" + salt + nonce + ciphertext
    expected_tag = hmac.new(mac_key, mac_input, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise SecretIntegrityError("Authenticated decryption failed: MAC mismatch.")
    return _xor_stream(enc_key, nonce, ciphertext)


def _load_or_create_master_key(key_path: Path, explicit_key: bytes | str | None) -> bytes:
    if explicit_key is not None:
        if isinstance(explicit_key, str):
            raw = explicit_key.encode("utf-8")
        else:
            raw = bytes(explicit_key)
        if not raw:
            raise SecretError("master_key must be non-empty.")
        return raw

    _ensure_private_dir(key_path.parent)
    _check_private_file(key_path)
    if key_path.exists():
        text = key_path.read_text(encoding="ascii").strip()
        try:
            key = base64.b64decode(text, validate=True)
        except ValueError as exc:
            raise SecretIntegrityError("Corrupted master key file.") from exc
        if len(key) < 16:
            raise SecretIntegrityError("Master key file is too short.")
        return key

    key = secrets.token_bytes(32)
    fsutil.atomic_write_text(key_path, base64.b64encode(key).decode("ascii") + "\n", mode=0o600)
    return key


class SecretBroker:
    """Secrets manager with optional keyring backend, encrypted 0600 store, and scoped env."""

    def __init__(
        self,
        store_path: Path | str,
        *,
        master_key: bytes | str | None = None,
        keyring_backend: Any = None,
        use_keyring: bool = False,
        keyring_service: str = "faraday-ops",
    ) -> None:
        self.store_path = Path(store_path)
        self._lock = threading.Lock()
        self._keyring_service = keyring_service
        self._keyring = keyring_backend
        if self._keyring is None and use_keyring:
            try:
                import keyring  # type: ignore[import-not-found]
                self._keyring = keyring
            except ImportError:
                self._keyring = None
        self._master_key = _load_or_create_master_key(
            self.store_path.with_name(self.store_path.name + ".key"),
            master_key,
        )

    def __repr__(self) -> str:
        backend = "keyring+encrypted" if self._keyring is not None else "encrypted_file"
        try:
            count = len(self.list_secrets())
        except SecretError:
            count = -1
        return f"SecretBroker(store={str(self.store_path)!r}, backend={backend!r}, count={count})"

    def _validate_name(self, name: str) -> str:
        cleaned = str(name).strip()
        if not cleaned or any(ord(ch) < 32 for ch in cleaned):
            raise SecretError("Secret name must be a non-empty printable string.")
        return cleaned

    def _load_store(self) -> dict[str, dict[str, Any]]:
        _ensure_private_dir(self.store_path.parent)
        _check_private_file(self.store_path)
        if not self.store_path.exists():
            return {}
        try:
            outer = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise SecretIntegrityError("Encrypted secret store could not be read.") from exc
        plaintext = _unseal_bytes(self._master_key, outer, aad=b"secret_broker_store_v1")
        try:
            records = json.loads(plaintext.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise SecretIntegrityError("Encrypted secret store payload was invalid.") from exc
        if not isinstance(records, dict):
            raise SecretIntegrityError("Encrypted secret store payload must be a dict.")
        return records

    def _save_store(self, records: dict[str, dict[str, Any]]) -> None:
        _ensure_private_dir(self.store_path.parent)
        _check_private_file(self.store_path)
        plaintext = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        envelope = _seal_bytes(self._master_key, plaintext, aad=b"secret_broker_store_v1")
        fsutil.atomic_write_text(
            self.store_path,
            json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n",
            mode=0o600,
        )

    def store_secret(
        self,
        name: str,
        value: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Persist a secret in the keyring (if enabled) or authenticated 0600 local store."""
        key = self._validate_name(name)
        if not isinstance(value, str) or not value:
            raise SecretError("Secret value must be a non-empty string.")
        with self._lock:
            records = self._load_store()
            entry: dict[str, Any] = {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "metadata": dict(metadata or {}),
                "backend": "keyring" if self._keyring is not None else "encrypted_file",
            }
            if self._keyring is not None:
                self._keyring.set_password(self._keyring_service, key, value)
            else:
                entry["value"] = value
            records[key] = entry
            self._save_store(records)

    def resolve_secret(self, name: str) -> str | None:
        """Resolve a stored secret by name, returning None if absent or revoked."""
        key = self._validate_name(name)
        with self._lock:
            records = self._load_store()
            entry = records.get(key)
            if not isinstance(entry, dict):
                return None
            if entry.get("backend") == "keyring" and self._keyring is not None:
                val = self._keyring.get_password(self._keyring_service, key)
                return str(val) if isinstance(val, str) and val else None
            val = entry.get("value")
            return str(val) if isinstance(val, str) and val else None

    def revoke_secret(self, name: str) -> bool:
        """Delete a secret from both keyring and encrypted store; return True if it existed."""
        key = self._validate_name(name)
        with self._lock:
            records = self._load_store()
            existed = key in records
            entry = records.pop(key, None)
            if self._keyring is not None and isinstance(entry, dict) and entry.get("backend") == "keyring":
                with contextlib.suppress(Exception):
                    self._keyring.delete_password(self._keyring_service, key)
            if existed:
                self._save_store(records)
            return existed

    def list_secrets(self) -> list[str]:
        """Return sorted secret names without exposing values."""
        with self._lock:
            return sorted(self._load_store().keys())

    def scoped_env(
        self,
        allowed_keys: Iterable[str],
        *,
        base_env: Mapping[str, str] | None = None,
        secret_mapping: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Return a minimal environment dict containing only explicit allowed_keys."""
        allowed = list(dict.fromkeys(str(k) for k in allowed_keys if str(k)))
        source = base_env if base_env is not None else os.environ
        env: dict[str, str] = {}
        for key in allowed:
            if key in source:
                env[key] = str(source[key])

        mapping = dict(secret_mapping or {})
        for key in allowed:
            secret_name = mapping.get(key, key)
            resolved = self.resolve_secret(secret_name)
            if resolved is not None:
                env[key] = resolved
        return env


class EncryptedSessionStore:
    """Session store supporting authenticated encryption, no_persistence digests, and TTL purge."""

    def __init__(
        self,
        store_dir: Path | str,
        *,
        master_key: bytes | str | None = None,
        persistence_mode: str = "encrypted",
        default_ttl_seconds: float | None = 86400.0,
    ) -> None:
        if persistence_mode not in ("encrypted", "no_persistence"):
            raise ValueError(f"Unsupported persistence_mode: {persistence_mode!r}")
        self.store_dir = Path(store_dir)
        self.persistence_mode = persistence_mode
        self.default_ttl_seconds = default_ttl_seconds
        self._lock = threading.Lock()
        self._master_key = _load_or_create_master_key(
            self.store_dir / ".session_master.key",
            master_key,
        )

    def __repr__(self) -> str:
        return (
            f"EncryptedSessionStore(store_dir={str(self.store_dir)!r}, "
            f"persistence_mode={self.persistence_mode!r})"
        )

    def _session_path(self, session_id: str) -> Path:
        cleaned = str(session_id).strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or cleaned.startswith("."):
            raise SessionStoreError("Invalid session_id.")
        return self.store_dir / f"{cleaned}.session.json"

    def save_session(
        self,
        session_id: str,
        *,
        transcript: list[dict[str, Any]] | str | None = None,
        metadata: dict[str, Any] | None = None,
        ttl_seconds: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Save a session encrypted on disk, or digest-only under no_persistence mode."""
        path = self._session_path(session_id)
        ts = float(now if now is not None else time.time())
        effective_ttl = self.default_ttl_seconds if ttl_seconds is None else ttl_seconds
        expires_at = (ts + float(effective_ttl)) if effective_ttl is not None else None

        transcript_bytes = json.dumps(
            transcript if transcript is not None else [],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        transcript_digest = hashlib.sha256(transcript_bytes).hexdigest()

        with self._lock:
            _ensure_private_dir(self.store_dir)
            _check_private_file(path)
            if self.persistence_mode == "no_persistence":
                record = {
                    "mode": "no_persistence",
                    "session_id": session_id,
                    "created_at": ts,
                    "expires_at": expires_at,
                    "transcript_digest": transcript_digest,
                    "transcript_stored": False,
                    "metadata": dict(metadata or {}),
                }
                fsutil.atomic_write_text(
                    path,
                    json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n",
                    mode=0o600,
                )
                return dict(record)

            payload = {
                "session_id": session_id,
                "created_at": ts,
                "expires_at": expires_at,
                "transcript_digest": transcript_digest,
                "transcript_stored": True,
                "metadata": dict(metadata or {}),
                "transcript": transcript,
            }
            envelope = _seal_bytes(
                self._master_key,
                json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8"),
                aad=session_id.encode("utf-8"),
            )
            wrapper = {
                "mode": "encrypted",
                "session_id": session_id,
                "expires_at": expires_at,
                "envelope": envelope,
            }
            fsutil.atomic_write_text(
                path,
                json.dumps(wrapper, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n",
                mode=0o600,
            )
            return payload

    def load_session(self, session_id: str, *, now: float | None = None) -> dict[str, Any] | None:
        """Load a session by ID, returning None (and removing) if expired or missing."""
        path = self._session_path(session_id)
        ts = float(now if now is not None else time.time())
        with self._lock:
            _check_private_file(path)
            if not path.exists():
                return None
            try:
                wrapper = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError) as exc:
                raise SessionStoreError("Session file could not be read.") from exc

            exp = wrapper.get("expires_at")
            if exp is not None and ts >= float(exp):
                path.unlink(missing_ok=True)
                return None

            if wrapper.get("mode") == "no_persistence":
                return {
                    "mode": "no_persistence",
                    "session_id": wrapper.get("session_id", session_id),
                    "created_at": wrapper.get("created_at"),
                    "expires_at": exp,
                    "transcript_digest": wrapper.get("transcript_digest", ""),
                    "transcript_stored": False,
                    "metadata": wrapper.get("metadata") or {},
                    "transcript": None,
                }

            envelope = wrapper.get("envelope")
            plaintext = _unseal_bytes(self._master_key, envelope, aad=session_id.encode("utf-8"))
            try:
                payload = json.loads(plaintext.decode("utf-8"))
            except (UnicodeError, ValueError) as exc:
                raise SessionStoreError("Decrypted session payload was invalid.") from exc
            return payload

    def delete_session(self, session_id: str) -> bool:
        """Remove a stored session file."""
        path = self._session_path(session_id)
        with self._lock:
            if path.is_symlink():
                raise SessionStoreError("Refusing to unlink symlinked session file.")
            if not path.exists():
                return False
            path.unlink()
            return True

    def purge_expired(self, *, now: float | None = None) -> int:
        """Delete all expired session files and return the number purged."""
        ts = float(now if now is not None else time.time())
        if not self.store_dir.exists():
            return 0
        purged = 0
        with self._lock:
            for path in sorted(self.store_dir.glob("*.session.json")):
                if path.is_symlink():
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, ValueError):
                    continue
                exp = data.get("expires_at")
                if exp is not None and ts >= float(exp):
                    path.unlink(missing_ok=True)
                    purged += 1
        return purged


@dataclass(frozen=True)
class NodeTrustProfile:
    """Trust and policy attestation profile for a remote execution node."""

    node_id: str
    allowed_classifications: tuple[str, ...]
    policy_hash: str
    attestation_digest: str
    public_key: str = ""
    verified_at: str = ""
    expires_at: float | None = None
    revoked: bool = False

    def __post_init__(self) -> None:
        if not self.node_id or not self.node_id.strip():
            raise ValueError("node_id must be non-empty")
        for cls in self.allowed_classifications:
            if cls not in CLASSIFICATIONS:
                raise ValueError(f"unknown classification in NodeTrustProfile: {cls!r}")


@dataclass(frozen=True)
class NodeAttestationResult:
    """Outcome of verifying a remote node's trust profile and policy attestation."""

    trusted: bool
    reason: str
    node_id: str
    allowed_classifications: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        return self.trusted

    def __bool__(self) -> bool:
        return self.trusted


def verify_node_attestation(
    profile: NodeTrustProfile,
    *,
    policy_hash: str,
    classification: str = "public",
    now: float | None = None,
) -> NodeAttestationResult:
    """Verify node attestation, expiry, policy hash binding, and permitted classification."""
    ts = float(now if now is not None else time.time())
    if profile.revoked:
        return NodeAttestationResult(False, "node trust profile is revoked", profile.node_id)
    if not profile.attestation_digest or not profile.attestation_digest.strip():
        return NodeAttestationResult(False, "node attestation digest is missing", profile.node_id)
    if profile.expires_at is not None and ts >= profile.expires_at:
        return NodeAttestationResult(False, "node trust attestation has expired", profile.node_id)
    if not policy_hash or not hmac.compare_digest(profile.policy_hash, policy_hash):
        return NodeAttestationResult(False, "node policy_hash mismatch", profile.node_id)
    if classification not in CLASSIFICATIONS:
        return NodeAttestationResult(False, f"unknown classification {classification!r}", profile.node_id)
    if classification not in profile.allowed_classifications:
        return NodeAttestationResult(
            False,
            f"classification {classification!r} is not permitted for node {profile.node_id}",
            profile.node_id,
        )
    return NodeAttestationResult(
        True,
        "node attestation verified",
        profile.node_id,
        allowed_classifications=profile.allowed_classifications,
    )


def trusted_classifications_for_node(
    profile: NodeTrustProfile,
    *,
    policy_hash: str,
    classification: str = "public",
    now: float | None = None,
) -> tuple[str, ...]:
    """Return attested classifications for check_transfer_policy/gate, or () on failure."""
    res = verify_node_attestation(
        profile,
        policy_hash=policy_hash,
        classification=classification,
        now=now,
    )
    return res.allowed_classifications if res.trusted else ()


@dataclass(frozen=True)
class AuditChainVerification:
    """Result of verifying a ChainedAuditLog hash chain."""

    valid: bool
    entries: int
    reason: str = ""
    broken_index: int | None = None
    head_hash: str = GENESIS_HASH

    def __bool__(self) -> bool:
        return self.valid


def _compute_entry_hash(
    *,
    seq: int,
    timestamp: str,
    event_type: str,
    payload: dict[str, Any],
    prev_hash: str,
) -> str:
    canonical = json.dumps(
        {
            "seq": seq,
            "timestamp": timestamp,
            "event_type": event_type,
            "payload": payload,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _redact_value(value: Any, *, key_name: str = "") -> Any:
    if key_name and _SENSITIVE_KEY_RE.search(key_name):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _redact_value(v, key_name=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        if _SENSITIVE_VALUE_RE.search(value):
            return "[REDACTED]"
        return value
    return value


class ChainedAuditLog:
    """Append-only JSONL audit log linked by SHA-256 hashes."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read_lines(self) -> list[dict[str, Any]]:
        _check_private_file(self.path)
        if not self.path.exists():
            return []
        entries: list[dict[str, Any]] = []
        raw_lines = self.path.read_text(encoding="utf-8").splitlines()
        for idx, line in enumerate(raw_lines):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                raise AuditLogError(f"Malformed JSON in audit log at line {idx}.") from exc
            if not isinstance(obj, dict):
                raise AuditLogError(f"Audit log line {idx} must be a JSON object.")
            entries.append(obj)
        return entries

    def append(self, event: dict[str, Any], *, event_type: str = "") -> dict[str, Any]:
        """Append an event linked to the previous record's SHA-256 hash."""
        if not isinstance(event, dict):
            raise AuditLogError("Audit event must be a dict.")
        with self._lock:
            _ensure_private_dir(self.path.parent)
            existing = self._read_lines()
            if existing:
                last = existing[-1]
                seq = int(last["seq"]) + 1
                prev_hash = str(last["entry_hash"])
            else:
                seq = 0
                prev_hash = GENESIS_HASH

            resolved_type = event_type or str(event.get("event_type") or event.get("action") or "event")
            timestamp = datetime.now(timezone.utc).isoformat()
            payload = dict(event)
            entry_hash = _compute_entry_hash(
                seq=seq,
                timestamp=timestamp,
                event_type=resolved_type,
                payload=payload,
                prev_hash=prev_hash,
            )
            record = {
                "seq": seq,
                "timestamp": timestamp,
                "event_type": resolved_type,
                "payload": payload,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
            }
            line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, line.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            return record

    def verify_chain(self) -> AuditChainVerification:
        """Verify sequence continuity and SHA-256 hash links for the entire log."""
        with self._lock:
            _check_private_file(self.path)
            if not self.path.exists():
                return AuditChainVerification(valid=True, entries=0, reason="empty log", head_hash=GENESIS_HASH)
            raw_lines = self.path.read_text(encoding="utf-8").splitlines()
            expected_prev = GENESIS_HASH
            count = 0
            for idx, line in enumerate(raw_lines):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    return AuditChainVerification(
                        valid=False,
                        entries=count,
                        reason=f"corrupted JSON at entry {idx}",
                        broken_index=idx,
                        head_hash=expected_prev,
                    )
                if not isinstance(entry, dict):
                    return AuditChainVerification(
                        valid=False,
                        entries=count,
                        reason=f"non-object entry at {idx}",
                        broken_index=idx,
                        head_hash=expected_prev,
                    )
                if entry.get("seq") != count:
                    return AuditChainVerification(
                        valid=False,
                        entries=count,
                        reason=f"sequence mismatch at entry {count}",
                        broken_index=count,
                        head_hash=expected_prev,
                    )
                prev_hash = str(entry.get("prev_hash") or "")
                if not hmac.compare_digest(prev_hash, expected_prev):
                    return AuditChainVerification(
                        valid=False,
                        entries=count,
                        reason=f"prev_hash mismatch at entry {count}",
                        broken_index=count,
                        head_hash=expected_prev,
                    )
                payload = entry.get("payload")
                if not isinstance(payload, dict):
                    return AuditChainVerification(
                        valid=False,
                        entries=count,
                        reason=f"invalid payload at entry {count}",
                        broken_index=count,
                        head_hash=expected_prev,
                    )
                expected_hash = _compute_entry_hash(
                    seq=int(entry["seq"]),
                    timestamp=str(entry.get("timestamp") or ""),
                    event_type=str(entry.get("event_type") or ""),
                    payload=payload,
                    prev_hash=prev_hash,
                )
                actual_hash = str(entry.get("entry_hash") or "")
                if not hmac.compare_digest(actual_hash, expected_hash):
                    return AuditChainVerification(
                        valid=False,
                        entries=count,
                        reason=f"entry_hash mismatch at entry {count}",
                        broken_index=count,
                        head_hash=expected_prev,
                    )
                expected_prev = actual_hash
                count += 1
            return AuditChainVerification(
                valid=True,
                entries=count,
                reason="chain verified",
                head_hash=expected_prev,
            )

    def export_redacted_bundle(self, output_path: Path | str | None = None) -> dict[str, Any]:
        """Export a redacted audit bundle without modifying the underlying log."""
        verification = self.verify_chain()
        with self._lock:
            entries = self._read_lines() if self.path.exists() else []
        redacted_entries = [
            {
                "seq": entry.get("seq"),
                "timestamp": entry.get("timestamp"),
                "event_type": entry.get("event_type"),
                "payload": _redact_value(entry.get("payload") or {}),
                "prev_hash": entry.get("prev_hash"),
                "entry_hash": entry.get("entry_hash"),
            }
            for entry in entries
        ]
        bundle = {
            "chain_valid": verification.valid,
            "verification_reason": verification.reason,
            "entry_count": len(redacted_entries),
            "head_hash": verification.head_hash,
            "entries": redacted_entries,
        }
        if output_path is not None:
            out = Path(output_path)
            _ensure_private_dir(out.parent)
            fsutil.atomic_write_text(
                out,
                json.dumps(bundle, indent=2, sort_keys=True, ensure_ascii=True) + "\n",
                mode=0o600,
            )
        return bundle
