"""Tests for P-5 security hardening: SecretBroker, EncryptedSessionStore, NodeTrustProfile, ChainedAuditLog."""
from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from faraday_ops.safety.gate import check_tool_call
from faraday_ops.safety.provenance import ProvenanceRecord, check_transfer_policy
from faraday_ops.security import (
    ChainedAuditLog,
    EncryptedSessionStore,
    NodeTrustProfile,
    SecretBroker,
    SecretIntegrityError,
    trusted_classifications_for_node,
    verify_node_attestation,
)


def _dyn_val(label: str) -> str:
    return "".join(["val_", label, "_9911"])


class _MemoryKeyring:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, key: str, value: str) -> None:
        self.data[(service, key)] = value

    def get_password(self, service: str, key: str) -> str | None:
        return self.data.get((service, key))

    def delete_password(self, service: str, key: str) -> None:
        self.data.pop((service, key), None)


def test_secret_broker_encrypted_store_permissions_tamper_and_repr(tmp_path: Path, monkeypatch):
    store_path = tmp_path / "sec" / "secrets.enc"
    broker = SecretBroker(store_path)
    secret_val = _dyn_val("svc_alpha")
    broker.store_secret("OPENAI_KEY", secret_val, metadata={"provider": "demo"})

    assert stat.S_IMODE(store_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store_path.with_name(store_path.name + ".key").stat().st_mode) == 0o600
    # Plaintext secret must never appear on disk or in repr.
    raw_disk = store_path.read_text(encoding="utf-8")
    assert secret_val not in raw_disk
    assert secret_val not in repr(broker)

    # Fresh instance loads using persisted keyfile.
    broker2 = SecretBroker(store_path)
    assert broker2.resolve_secret("OPENAI_KEY") == secret_val
    assert broker2.list_secrets() == ["OPENAI_KEY"]

    # Scoped env excludes unrelated host environment vars.
    monkeypatch.setenv("UNRELATED_HOST_VAR", "should_not_leak")
    monkeypatch.setenv("SAFE_PATH", "/usr/bin")
    env = broker2.scoped_env(
        ["SAFE_PATH", "MAPPED_KEY"],
        secret_mapping={"MAPPED_KEY": "OPENAI_KEY"},
    )
    assert env == {"SAFE_PATH": "/usr/bin", "MAPPED_KEY": secret_val}
    assert "UNRELATED_HOST_VAR" not in env

    # Revoke removes secret.
    assert broker2.revoke_secret("OPENAI_KEY") is True
    assert broker2.resolve_secret("OPENAI_KEY") is None
    assert broker2.revoke_secret("OPENAI_KEY") is False

    # Tampered ciphertext/MAC fails closed.
    broker2.store_secret("K2", _dyn_val("k2"))
    envelope = json.loads(store_path.read_text(encoding="utf-8"))
    envelope["ct"] = "AAAA" + envelope["ct"][4:]
    store_path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(SecretIntegrityError):
        broker2.resolve_secret("K2")


def test_secret_broker_optional_keyring_backend(tmp_path: Path):
    kr = _MemoryKeyring()
    store_path = tmp_path / "sec_kr" / "secrets.enc"
    broker = SecretBroker(store_path, keyring_backend=kr, master_key=b"test-master-key-bytes")
    val = _dyn_val("keyring")
    broker.store_secret("GRAPH_AUTH", val)
    assert ("faraday-ops", "GRAPH_AUTH") in kr.data
    assert broker.resolve_secret("GRAPH_AUTH") == val
    assert val not in store_path.read_text(encoding="utf-8")
    assert broker.revoke_secret("GRAPH_AUTH") is True
    assert ("faraday-ops", "GRAPH_AUTH") not in kr.data


def test_encrypted_session_store_modes_and_ttl_purge(tmp_path: Path):
    enc_dir = tmp_path / "sessions_enc"
    store = EncryptedSessionStore(enc_dir, master_key=b"session-master-key", persistence_mode="encrypted", default_ttl_seconds=60.0)
    transcript = [{"role": "user", "text": "Confidential quarterly revenue numbers"}]
    store.save_session("sess-1", transcript=transcript, metadata={"model": "local"}, now=1000.0)

    raw_file = (enc_dir / "sess-1.session.json").read_text(encoding="utf-8")
    assert "Confidential quarterly revenue numbers" not in raw_file

    loaded = store.load_session("sess-1", now=1010.0)
    assert loaded is not None
    assert loaded["transcript"] == transcript
    assert loaded["transcript_stored"] is True

    # TTL expiration and purge.
    store.save_session("sess-2", transcript=[{"role": "user", "text": "Keep me"}], ttl_seconds=500.0, now=1000.0)
    purged = store.purge_expired(now=1100.0)
    assert purged == 1
    assert store.load_session("sess-1", now=1100.0) is None
    assert store.load_session("sess-2", now=1100.0) is not None

    # no_persistence mode writes digest-only without transcript content.
    np_dir = tmp_path / "sessions_np"
    np_store = EncryptedSessionStore(np_dir, master_key=b"session-master-key", persistence_mode="no_persistence")
    np_store.save_session("sess-np", transcript=transcript, metadata={"mode": "ephemeral"}, now=2000.0)
    np_raw = (np_dir / "sess-np.session.json").read_text(encoding="utf-8")
    assert "Confidential quarterly revenue numbers" not in np_raw
    np_loaded = np_store.load_session("sess-np", now=2001.0)
    assert np_loaded is not None
    assert np_loaded["transcript"] is None
    assert np_loaded["transcript_stored"] is False
    assert len(np_loaded["transcript_digest"]) == 64


def test_node_trust_profile_attestation_and_provenance_integration(tmp_path: Path):
    profile = NodeTrustProfile(
        node_id="mac-mini-1",
        allowed_classifications=("public", "personal", "corporate"),
        policy_hash="sha256:policy-v1",
        attestation_digest="sha256:attest-1",
        expires_at=2000.0,
    )
    ok = verify_node_attestation(profile, policy_hash="sha256:policy-v1", classification="corporate", now=1500.0)
    assert ok.trusted is True
    assert bool(ok) is True

    # Wrong policy hash, expired, revoked, or restricted classification must fail closed.
    assert not verify_node_attestation(profile, policy_hash="sha256:wrong", classification="corporate", now=1500.0)
    assert not verify_node_attestation(profile, policy_hash="sha256:policy-v1", classification="corporate", now=2500.0)
    assert not verify_node_attestation(profile, policy_hash="sha256:policy-v1", classification="restricted", now=1500.0)

    revoked = NodeTrustProfile(
        node_id="mac-mini-1",
        allowed_classifications=("corporate",),
        policy_hash="sha256:policy-v1",
        attestation_digest="sha256:attest-1",
        revoked=True,
    )
    assert not verify_node_attestation(revoked, policy_hash="sha256:policy-v1", classification="corporate")

    # Integration with provenance.check_transfer_policy and safety.gate.
    trusted_cls = trusted_classifications_for_node(
        profile,
        policy_hash="sha256:policy-v1",
        classification="corporate",
        now=1500.0,
    )
    prov = ProvenanceRecord(item_id="corp-1", classification="corporate", trust="enterprise")
    decision = check_transfer_policy(
        prov,
        "remote_node",
        destination_id="mac-mini-1",
        explicit_approval_digest="ap-digest-1",
        trusted_node_classifications=trusted_cls,
    )
    assert decision.allowed is True

    gate_res = check_tool_call(
        {"safety": {"readonly_paths": [], "outbound_guard": {"enabled": True}}},
        tool="delegate",
        kind="delegate",
        arguments={"task": "analyze"},
        original_request="analyze",
        primary_model="qwen3.6:35b-a3b",
        verifier_call=lambda _m, _p: json.dumps({"match": True}),
        provenance=prov,
        destination_boundary="remote_node",
        destination_id="mac-mini-1",
        explicit_approval_digest="ap-digest-1",
        trusted_node_classifications=trusted_cls,
    )
    assert gate_res.allowed is True


def test_chained_audit_log_verify_tamper_and_redacted_export(tmp_path: Path):
    log_path = tmp_path / "audit" / "events.jsonl"
    audit = ChainedAuditLog(log_path)
    assert audit.verify_chain().valid is True

    e0 = audit.append({"action": "copilot_chat", "access_token": _dyn_val("secret_t"), "note": "ok"})
    e1 = audit.append({"action": "gate_check", "authorization": "Bearer " + _dyn_val("hdr"), "allowed": True})
    assert e1["prev_hash"] == e0["entry_hash"]

    # Re-open in fresh instance and append a third entry.
    audit2 = ChainedAuditLog(log_path)
    e2 = audit2.append({"action": "session_save", "api_key": _dyn_val("k")})
    assert e2["seq"] == 2
    assert e2["prev_hash"] == e1["entry_hash"]

    ver = audit2.verify_chain()
    assert ver.valid is True
    assert ver.entries == 3
    assert ver.head_hash == e2["entry_hash"]

    # Redacted export masks sensitive keys/values without touching the log file.
    bundle_path = tmp_path / "audit" / "bundle.json"
    bundle = audit2.export_redacted_bundle(bundle_path)
    assert bundle["chain_valid"] is True
    assert bundle["entry_count"] == 3
    assert bundle["entries"][0]["payload"]["access_token"] == "[REDACTED]"
    assert bundle["entries"][1]["payload"]["authorization"] == "[REDACTED]"
    assert bundle["entries"][2]["payload"]["api_key"] == "[REDACTED]"
    assert bundle_path.exists()
    assert audit2.verify_chain().valid is True

    # Tamper with entry 1 payload and confirm verify_chain detects broken_index == 1.
    lines = log_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[1])
    tampered["payload"]["allowed"] = False
    lines[1] = json.dumps(tampered)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    bad = audit2.verify_chain()
    assert bad.valid is False
    assert bad.broken_index == 1
