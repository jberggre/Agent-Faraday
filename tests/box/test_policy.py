"""Tests for Faraday Box policy classifier."""
from __future__ import annotations

import pytest
from pathlib import Path

from faraday_ops.box.policy import (
    REASONS,
    Verdict,
    classify,
)
from faraday_ops.box.config import BoxConfigError


class TestReasonsVocabulary:
    """Test that all reasons are in the closed vocabulary."""

    def test_all_reasons_in_vocabulary(self):
        # Test various scenarios that should produce different reasons
        test_cases = [
            ({"enabled": False}, None, None, None, None, "disabled"),
            ({"enabled": True}, "/home/user/.ssh/id_rsa", None, None, Path("/home/user"), "protected path"),
            ({"enabled": True}, "/workspace/.env", None, "/workspace", None, "secrets file"),
            ({"enabled": True}, None, "Card: 4242424242424242", None, None, "secret content"),
            ({"enabled": True}, None, "passport number", None, None, "secret content"),
            ({"enabled": True}, None, "private keyword here", None, None, "not boxed"),
            ({"enabled": True}, "/outside/workspace/file.txt", None, "/workspace", None, "outside workspace"),
            ({"enabled": True}, "/workspace/file.txt", None, "/workspace", None, "not boxed"),
        ]

        for cfg, path, text, workspace, home, expected_reason in test_cases:
            verdict = classify(path=path, text=text, workspace=workspace, cfg=cfg, home=home)
            assert verdict.reason in REASONS, f"Reason {verdict.reason!r} not in REASONS"
            assert len(verdict.reason) <= 40, f"Reason {verdict.reason!r} exceeds 40 chars"
            assert verdict.reason == expected_reason, f"Expected {expected_reason!r}, got {verdict.reason!r}"

    def test_reason_length_constraint(self):
        """All reasons must be <= 40 characters."""
        for reason in REASONS:
            assert len(reason) <= 40, f"Reason {reason!r} is {len(reason)} chars"


class TestConfidenceLevels:
    """Test confidence level assignments."""

    def test_high_confidence_for_protected_paths(self):
        verdict = classify(path="/home/user/.ssh/id_rsa", cfg={"enabled": True}, home=Path("/home/user"))
        assert verdict.confidence == "high"
        assert verdict.reason == "protected path"

    def test_high_confidence_for_secret_content(self):
        verdict = classify(text="Card: 4242424242424242", cfg={"enabled": True})
        assert verdict.confidence == "high"
        assert verdict.reason == "secret content"

    def test_medium_confidence_for_personal_document(self):
        verdict = classify(path="/workspace/passport.pdf", cfg={"enabled": True})
        assert verdict.confidence == "medium"
        assert verdict.reason == "personal document"

    def test_low_confidence_for_not_boxed(self):
        verdict = classify(path="/workspace/file.txt", workspace="/workspace", cfg={"enabled": True})
        assert verdict.confidence == "low"
        assert verdict.reason == "not boxed"


class TestDisabledBox:
    """Test behavior when box is disabled."""

    def test_disabled_returns_disabled_reason(self):
        verdict = classify(path="/home/user/.ssh/id_rsa", cfg={"enabled": False})
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "disabled"
        assert verdict.pattern == "box.enabled"

    def test_disabled_ignores_all_checks(self):
        # Even with secrets, disabled box should return disabled
        verdict = classify(text="Card: 4242424242424242", cfg={"enabled": False})
        assert verdict.boxed is False
        assert verdict.reason == "disabled"


class TestProtectedPaths:
    """Test protected path detection."""

    def test_ssh_directory_protected(self):
        verdict = classify(path="/home/user/.ssh/id_rsa", cfg={"enabled": True}, home=Path("/home/user"))
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "protected path"

    def test_aws_directory_protected(self):
        verdict = classify(path="/home/user/.aws/credentials", cfg={"enabled": True}, home=Path("/home/user"))
        assert verdict.boxed is True
        assert verdict.reason == "protected path"

    def test_shell_config_protected(self):
        verdict = classify(path="/home/user/.bashrc", cfg={"enabled": True}, home=Path("/home/user"))
        assert verdict.boxed is True
        assert verdict.reason == "protected path"

    def test_readonly_paths_protected(self):
        verdict = classify(
            path="/home/user/readonly/file.txt",
            cfg={"enabled": True},
            readonly_paths=("/home/user/readonly",),
        )
        assert verdict.boxed is True
        assert verdict.reason == "protected path"


class TestPrivateProjects:
    """Test private project detection from improve config."""

    def test_private_project_boxed(self):
        verdict = classify(
            path="/home/user/private/file.txt",
            cfg={"enabled": True},
            private_projects=["/home/user/private"],
        )
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "private project"

    def test_private_project_parent_directory(self):
        verdict = classify(
            path="/home/user/private/subdir/file.txt",
            cfg={"enabled": True},
            private_projects=["/home/user/private"],
        )
        assert verdict.boxed is True
        assert verdict.reason == "private project"

    def test_private_projects_disabled(self):
        verdict = classify(
            path="/home/user/private/file.txt",
            cfg={"enabled": True, "projects_from_improve": False},
            private_projects=["/home/user/private"],
        )
        # Should not be boxed as private project
        assert verdict.reason != "private project"


class TestBoxPathsGlobs:
    """Test box.paths glob matching."""

    def test_env_file_matched(self):
        cfg = {
            "enabled": True,
            "paths": [".env", ".env.*"],
        }
        verdict = classify(path="/workspace/.env", workspace="/workspace", cfg=cfg)
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "secrets file"

    def test_pem_file_matched(self):
        cfg = {
            "enabled": True,
            "paths": ["**/*.pem"],
        }
        verdict = classify(path="/workspace/certs/key.pem", workspace="/workspace", cfg=cfg)
        assert verdict.boxed is True
        assert verdict.reason == "secrets file"

    def test_glob_not_matched(self):
        cfg = {
            "enabled": True,
            "paths": ["**/*.pem"],
        }
        verdict = classify(path="/workspace/file.txt", workspace="/workspace", cfg=cfg)
        assert verdict.reason != "secrets file"


class TestPersonalDocumentCues:
    """Test personal document filename detection."""

    def test_passport_detected(self):
        verdict = classify(path="/workspace/passport.pdf", cfg={"enabled": True})
        assert verdict.boxed is True
        assert verdict.confidence == "medium"
        assert verdict.reason == "personal document"

    def test_w2_detected(self):
        verdict = classify(path="/workspace/w-2-2024.pdf", cfg={"enabled": True})
        assert verdict.boxed is True
        assert verdict.reason == "personal document"

    def test_contract_detected(self):
        verdict = classify(path="/workspace/contract.pdf", cfg={"enabled": True})
        assert verdict.boxed is True
        assert verdict.reason == "personal document"

    def test_no_cue_not_detected(self):
        verdict = classify(path="/workspace/file.txt", cfg={"enabled": True})
        assert verdict.reason != "personal document"


class TestSecretContent:
    """Test secret content detection in text."""

    def test_credit_card_detected(self):
        verdict = classify(text="Card: 4242424242424242", cfg={"enabled": True})
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "secret content"

    def test_ssn_detected(self):
        verdict = classify(text="SSN: 123-45-6789", cfg={"enabled": True})
        assert verdict.boxed is True
        assert verdict.reason == "secret content"

    def test_api_key_detected(self):
        verdict = classify(text="-----BEGIN " + "PRIVATE KEY-----", cfg={"enabled": True})
        assert verdict.boxed is True
        assert verdict.reason == "secret content"

    def test_clean_text_not_detected(self):
        verdict = classify(text="Hello world", cfg={"enabled": True})
        assert verdict.reason != "secret content"

    def test_scan_secrets_disabled(self):
        cfg = {
            "enabled": True,
            "scan_secrets": False,
        }
        verdict = classify(text="Card: 4242424242424242", cfg=cfg)
        # Should not detect as secret content when scan_secrets is False
        assert verdict.reason != "secret content"


class TestPrivateKeywords:
    """Test private keyword detection."""

    def test_keyword_detected(self):
        verdict = classify(
            text="This is confidential data",
            cfg={"enabled": True},
            private_keywords=["confidential"],
        )
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "private keyword"

    def test_keywords_disabled(self):
        verdict = classify(
            text="This is confidential data",
            cfg={"enabled": True, "keywords_from_seats": False},
            private_keywords=["confidential"],
        )
        # Should not detect as private keyword when keywords_from_seats is False
        assert verdict.reason != "private keyword"


class TestOutsideWorkspace:
    """Test outside workspace detection."""

    def test_outside_workspace_detected(self):
        verdict = classify(
            path="/outside/file.txt",
            workspace="/workspace",
            cfg={"enabled": True},
        )
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "outside workspace"

    def test_inside_workspace_not_outside(self):
        verdict = classify(
            path="/workspace/file.txt",
            workspace="/workspace",
            cfg={"enabled": True},
        )
        assert verdict.reason != "outside workspace"


class TestNotBoxed:
    """Test not boxed detection."""

    def test_unboxed_file(self):
        verdict = classify(
            path="/workspace/file.txt",
            workspace="/workspace",
            cfg={"enabled": True},
        )
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "not boxed"


class TestMalformedConfig:
    """Test that malformed config raises BoxConfigError."""

    def test_unknown_key_raises(self):
        with pytest.raises(BoxConfigError):
            classify(cfg={"enabled": True, "unknown_key": 123})

    def test_invalid_glob_raises(self):
        with pytest.raises(BoxConfigError):
            classify(cfg={"enabled": True, "paths": ["/absolute/path"]})


class TestVerdictStructure:
    """Test Verdict dataclass structure."""

    def test_verdict_is_frozen(self):
        verdict = Verdict(True, "high", "protected path")
        with pytest.raises(Exception):  # FrozenInstanceError
            verdict.boxed = False

    def test_verdict_fields(self):
        verdict = Verdict(True, "high", "protected path", "pattern", "item")
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "protected path"
        assert verdict.pattern == "pattern"
        assert verdict.item_id == "item"

    def test_verdict_defaults(self):
        verdict = Verdict(True, "high", "protected path")
        assert verdict.pattern is None
        assert verdict.item_id is None


class TestSecretNeverInVerdict:
    """Test that matched secret text never appears in reason or pattern."""

    def test_secret_not_in_reason(self):
        verdict = classify(text="Card: 4242424242424242", cfg={"enabled": True})
        assert "4242424242424242" not in verdict.reason
        assert verdict.pattern is None or "4242424242424242" not in verdict.pattern

    def test_secret_not_in_pattern(self):
        verdict = classify(text="SSN: 123-45-6789", cfg={"enabled": True})
        assert "123-45-6789" not in (verdict.pattern or "")


class TestExceptAndProjectFile:
    """Verify box.except, .faraday-box.yaml, parent dirs, and full config propagation."""

    def test_except_unboxes_glob_but_not_protected_or_private_project(self, tmp_path: Path):
        ws = tmp_path / "ws"
        ws.mkdir()
        home = tmp_path / "home"
        (home / ".ssh").mkdir(parents=True)
        ssh_key = home / ".ssh" / "id_rsa"
        ssh_key.write_text("dummy", encoding="utf-8")

        cfg = {
            "box": {"enabled": True, "paths": ["**/*.pem"], "except": ["public.pem", "**/.ssh/**"]},
            "improve": {"private_projects": [str(ws / "client")]},
        }
        assert classify(path=ws / "public.pem", workspace=ws, cfg=cfg, home=home).boxed is False
        assert classify(path=ssh_key, workspace=ws, cfg=cfg, home=home).boxed is True
        assert classify(path=ws / "client" / "public.pem", workspace=ws, cfg=cfg, home=home).boxed is True

    def test_project_file_adds_boxing_and_ignores_except(self, tmp_path: Path):
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / ".faraday-box.yaml").write_text("paths:\n  - 'vault/**'\n", encoding="utf-8")
        cfg = {"box": {"enabled": True, "paths": [], "except": ["vault/**"]}}
        verdict = classify(path=ws / "vault" / "notes.txt", workspace=ws, cfg=cfg)
        assert verdict.boxed is True
        assert verdict.reason == "secrets file"

    def test_parent_directory_of_secrets_glob_is_boxed(self, tmp_path: Path):
        ws = tmp_path / "ws"
        (ws / "secrets").mkdir(parents=True)
        cfg = {"enabled": True, "paths": ["**/secrets/**"]}
        verdict = classify(path=ws / "secrets", workspace=ws, cfg=cfg)
        assert verdict.boxed is True
        assert verdict.reason == "secrets file"