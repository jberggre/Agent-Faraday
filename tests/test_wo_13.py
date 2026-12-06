"""WO-13 — Standing grants expire and re-scan content."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch



from faraday_ops.safety.approvals import (
    StandingGrantStore,
)


class TestGrantExpiry:
    """Grants with expires_at must not authorize after expiry."""

    def test_new_grant_has_expires_at(self, tmp_path: Path):
        store = StandingGrantStore(tmp_path / "sg.json")
        rec = store.grant("send", "alice@example.com")
        assert "expires_at" in rec
        assert rec["remaining_uses"] == 1

    def test_expired_grant_does_not_authorize(self, tmp_path: Path):
        """Grant created with a very short expiry should be expired immediately."""
        store = StandingGrantStore(tmp_path / "sg.json")
        # Create grant that expires in 0 seconds (already expired)
        store.grant("send", "alice@example.com", expires_after_seconds=0.0)
        assert store.is_granted("send", "alice@example.com") is False

    def test_non_expired_grant_authorizes(self, tmp_path: Path):
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("send", "alice@example.com", expires_after_seconds=3600.0)
        assert store.is_granted("send", "alice@example.com") is True


class TestMaxUses:
    """Grants with max_uses must decrement and stop after exhaustion."""

    def test_max_uses_decrements(self, tmp_path: Path):
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("post", "alice@example.com", max_uses=2)
        assert store.is_granted("post", "alice@example.com") is True
        assert store.is_granted("post", "alice@example.com") is True
        assert store.is_granted("post", "alice@example.com") is False

    def test_single_use_exhausted(self, tmp_path: Path):
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("send", "bob@example.com", max_uses=1)
        assert store.is_granted("send", "bob@example.com") is True
        assert store.is_granted("send", "bob@example.com") is False


class TestContentRescan:
    """When content is provided, scan_outbound must be re-run."""

    @patch("faraday_ops.safety.outbound_guard.scan_outbound")
    def test_content_change_blocks_grant(self, mock_scan, tmp_path: Path):
        """If new content triggers a block, the grant should not authorize."""
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("send", "alice@example.com", expires_after_seconds=3600.0)

        # First call: clean content
        mock_scan.return_value = type("Result", (), {"blocked": False})()
        assert store.is_granted("send", "alice@example.com", content="Hello world") is True

        # Second call: sensitive content triggers block
        mock_scan.return_value = type("Result", (), {"blocked": True, "patterns": ("financial_details",)})()
        assert store.is_granted("send", "alice@example.com", content="My bank account is 12345") is False

    @patch("faraday_ops.safety.outbound_guard.scan_outbound")
    def test_empty_content_skips_scan(self, mock_scan, tmp_path: Path):
        """When content is empty, scan should not be called."""
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("send", "alice@example.com", expires_after_seconds=3600.0)
        assert store.is_granted("send", "alice@example.com") is True
        mock_scan.assert_not_called()


class TestMigration:
    """Legacy grants without expires_at must be treated as expired."""

    def test_legacy_grant_migrated_to_expired(self, tmp_path: Path):
        """A grant file with no expires_at should be migrated and show as expired."""
        store_path = tmp_path / "sg.json"
        # Write a legacy-style grant (no expires_at, no remaining_uses)
        legacy = [
            {
                "id": "sg-legacy1",
                "action_kind": "send",
                "recipient": "old@example.com",
                "created_at": "2025-01-01T00:00:00+00:00",
            }
        ]
        store_path.write_text(json.dumps(legacy), encoding="utf-8")

        # Loading the store should migrate and mark as expired
        store = StandingGrantStore(store_path)
        assert store.is_granted("send", "old@example.com") is False

    def test_migrated_file_has_expires_at(self, tmp_path: Path):
        """After migration, the file should have expires_at on all records."""
        store_path = tmp_path / "sg.json"
        legacy = [
            {
                "id": "sg-legacy2",
                "action_kind": "post",
                "recipient": "old2@example.com",
                "created_at": "2025-01-01T00:00:00+00:00",
            }
        ]
        store_path.write_text(json.dumps(legacy), encoding="utf-8")

        StandingGrantStore(store_path)  # triggers migration
        data = json.loads(store_path.read_text(encoding="utf-8"))
        assert "expires_at" in data[0]


class TestListGrants:
    """list_grants should only return non-expired grants and include age."""

    def test_list_excludes_expired(self, tmp_path: Path):
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("send", "alice@example.com", expires_after_seconds=3600.0)
        store.grant("post", "bob@example.com", expires_after_seconds=0.0)  # expired
        listed = store.list_grants()
        assert len(listed) == 1
        assert listed[0]["recipient"] == "alice@example.com"

    def test_list_includes_age(self, tmp_path: Path):
        store = StandingGrantStore(tmp_path / "sg.json")
        store.grant("send", "alice@example.com", expires_after_seconds=3600.0)
        listed = store.list_grants()
        assert "age_seconds" in listed[0]
        assert isinstance(listed[0]["age_seconds"], (int, float))


class TestRevokeStillWorks:
    """Revoke should still work on migrated grants."""

    def test_revoke_migrated_grant(self, tmp_path: Path):
        store_path = tmp_path / "sg.json"
        legacy = [
            {
                "id": "sg-rev1",
                "action_kind": "send",
                "recipient": "revoked@example.com",
                "created_at": "2025-01-01T00:00:00+00:00",
            }
        ]
        store_path.write_text(json.dumps(legacy), encoding="utf-8")
        store = StandingGrantStore(store_path)
        assert store.revoke("sg-rev1") is True
        assert store.list_grants() == []
