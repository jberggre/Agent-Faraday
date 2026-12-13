"""Tests for Faraday Box configuration loader and validation."""
from __future__ import annotations

import pytest

from faraday_ops.box.config import (
    DEFAULT_BOX_PATHS,
    DEFAULTS,
    BoxConfigError,
    load_box_config,
    validate_box_config,
)


class TestDefaults:
    """Test that defaults are applied correctly."""

    def test_empty_config_gets_defaults(self):
        result = load_box_config(None)
        assert result["enabled"] is False
        assert result["paths"] == list(DEFAULT_BOX_PATHS)
        assert result["except"] == []
        assert result["ocr"] == "auto"
        assert result["remember_allow"] == "session"
        assert result["return"] == "auto"
        assert result["bash"] == "touching"
        assert result["receipts_days"] == 90
        assert result["max_items"] == 20
        assert result["max_file_bytes"] == 262144
        assert result["timeout_s"] == 180
        assert result["trusted_model_hosts"] == []
        assert result["project_file"] is True

    def test_defaults_match_appendix_c(self):
        # Verify all expected keys are present.
        expected_keys = {
            "enabled", "paths", "except", "projects_from_improve",
            "keywords_from_seats", "content_scan", "scan_secrets", "ocr",
            "ask_on_medium", "remember_allow", "eager_review", "return",
            "show_paths", "bash", "receipts_days", "store_return",
            "allow_unsandboxed", "max_items", "max_file_bytes", "timeout_s",
            "trusted_model_hosts", "project_file",
        }
        assert set(DEFAULTS.keys()) == expected_keys


class TestUnknownKeys:
    """Test that unknown keys are rejected."""

    def test_unknown_key_raises(self):
        with pytest.raises(BoxConfigError, match="unknown key"):
            load_box_config({"enabled": True, "bogus_key": 123})

    def test_multiple_unknown_keys(self):
        with pytest.raises(BoxConfigError, match="unknown key"):
            load_box_config({"foo": 1, "bar": 2})


class TestInvalidEnums:
    """Test that invalid enum values are rejected."""

    def test_invalid_ocr(self):
        with pytest.raises(BoxConfigError, match="box.ocr"):
            load_box_config({"ocr": "invalid"})

    def test_invalid_remember_allow(self):
        with pytest.raises(BoxConfigError, match="box.remember_allow"):
            load_box_config({"remember_allow": "invalid"})

    def test_invalid_return(self):
        with pytest.raises(BoxConfigError, match="box.return"):
            load_box_config({"return": "invalid"})

    def test_invalid_bash(self):
        with pytest.raises(BoxConfigError, match="box.bash"):
            load_box_config({"bash": "invalid"})

    def test_valid_ocr_values(self):
        for val in ("auto", "tesseract", "vision", "off"):
            result = load_box_config({"ocr": val})
            assert result["ocr"] == val

    def test_valid_remember_allow_values(self):
        for val in ("session", "once", "project"):
            result = load_box_config({"remember_allow": val})
            assert result["remember_allow"] == val

    def test_valid_return_values(self):
        for val in ("auto", "findings", "summary", "answer", "none"):
            result = load_box_config({"return": val})
            assert result["return"] == val

    def test_valid_bash_values(self):
        for val in ("touching", "all", "off"):
            result = load_box_config({"bash": val})
            assert result["bash"] == val


class TestOutOfRangeInts:
    """Test that out-of-range integers are rejected."""

    def test_receipts_days_too_low(self):
        with pytest.raises(BoxConfigError, match="box.receipts_days"):
            load_box_config({"receipts_days": 0})

    def test_max_items_too_low(self):
        with pytest.raises(BoxConfigError, match="box.max_items"):
            load_box_config({"max_items": 0})

    def test_max_items_too_high(self):
        with pytest.raises(BoxConfigError, match="box.max_items"):
            load_box_config({"max_items": 51})

    def test_max_file_bytes_too_low(self):
        with pytest.raises(BoxConfigError, match="box.max_file_bytes"):
            load_box_config({"max_file_bytes": 512})

    def test_timeout_s_too_low(self):
        with pytest.raises(BoxConfigError, match="box.timeout_s"):
            load_box_config({"timeout_s": 5})

    def test_timeout_s_too_high(self):
        with pytest.raises(BoxConfigError, match="box.timeout_s"):
            load_box_config({"timeout_s": 601})

    def test_bool_as_int_rejected(self):
        with pytest.raises(BoxConfigError, match="box.receipts_days"):
            load_box_config({"receipts_days": True})

    def test_valid_ranges(self):
        result = load_box_config({
            "receipts_days": 1,
            "max_items": 1,
            "max_file_bytes": 1024,
            "timeout_s": 10,
        })
        assert result["receipts_days"] == 1
        assert result["max_items"] == 1
        assert result["max_file_bytes"] == 1024
        assert result["timeout_s"] == 10

        result = load_box_config({
            "receipts_days": 10**9,
            "max_items": 50,
            "max_file_bytes": 10**12,
            "timeout_s": 600,
        })
        assert result["receipts_days"] == 10**9
        assert result["max_items"] == 50
        assert result["max_file_bytes"] == 10**12
        assert result["timeout_s"] == 600


class TestGlobValidation:
    """Test that invalid glob patterns are rejected."""

    def test_absolute_path_rejected(self):
        with pytest.raises(BoxConfigError, match="must be relative"):
            load_box_config({"paths": ["/etc/passwd"]})

    def test_dotdot_traversal_rejected(self):
        with pytest.raises(BoxConfigError, match="must not contain"):
            load_box_config({"paths": ["../secrets"]})

    def test_dotdot_in_middle_rejected(self):
        with pytest.raises(BoxConfigError, match="must not contain"):
            load_box_config({"paths": ["foo/../bar"]})

    def test_empty_string_rejected(self):
        with pytest.raises(BoxConfigError, match="must be non-empty"):
            load_box_config({"paths": [""]})

    def test_non_string_rejected(self):
        with pytest.raises(BoxConfigError, match="must be a string"):
            load_box_config({"paths": [123]})

    def test_valid_globs(self):
        result = load_box_config({"paths": ["**/*.pem", "secrets/**"]})
        assert result["paths"] == ["**/*.pem", "secrets/**"]

    def test_valid_except_globs(self):
        result = load_box_config({"except": ["**/public/**"]})
        assert result["except"] == ["**/public/**"]


class TestValidOverrides:
    """Test that valid overrides work correctly."""

    def test_enable_box(self):
        result = load_box_config({"enabled": True})
        assert result["enabled"] is True

    def test_custom_paths(self):
        result = load_box_config({"paths": ["custom/**", "*.key"]})
        assert result["paths"] == ["custom/**", "*.key"]

    def test_custom_trusted_hosts(self):
        result = load_box_config({"trusted_model_hosts": ["api.example.com"]})
        assert result["trusted_model_hosts"] == ["api.example.com"]

    def test_all_booleans(self):
        result = load_box_config({
            "enabled": True,
            "projects_from_improve": False,
            "keywords_from_seats": False,
            "content_scan": False,
            "scan_secrets": False,
            "ask_on_medium": False,
            "eager_review": False,
            "show_paths": False,
            "store_return": True,
            "allow_unsandboxed": True,
            "project_file": False,
        })
        assert result["enabled"] is True
        assert result["projects_from_improve"] is False
        assert result["keywords_from_seats"] is False
        assert result["content_scan"] is False
        assert result["scan_secrets"] is False
        assert result["ask_on_medium"] is False
        assert result["eager_review"] is False
        assert result["show_paths"] is False
        assert result["store_return"] is True
        assert result["allow_unsandboxed"] is True
        assert result["project_file"] is False


class TestValidateBoxConfig:
    """Test the validate_box_config function."""

    def test_empty_config_no_warnings(self):
        warnings = validate_box_config(None)
        assert warnings == []

    def test_enabled_without_private_seat_warns(self):
        warnings = validate_box_config({"enabled": True})
        assert len(warnings) == 1
        assert "private_ok" in warnings[0]

    def test_allow_unsandboxed_warns(self):
        warnings = validate_box_config({"allow_unsandboxed": True})
        assert len(warnings) == 1
        assert "sandbox" in warnings[0]

    def test_store_return_warns(self):
        warnings = validate_box_config({"store_return": True})
        assert len(warnings) == 1
        assert "stored" in warnings[0]

    def test_multiple_warnings(self):
        warnings = validate_box_config({
            "enabled": True,
            "allow_unsandboxed": True,
            "store_return": True,
        })
        assert len(warnings) == 3

    def test_non_dict_returns_warning(self):
        warnings = validate_box_config("not a dict")
        assert len(warnings) == 1
        assert "not a dict" in warnings[0]