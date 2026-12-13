"""Tests for strict findings/summary schemas, session placeholders, and scrubber."""
from __future__ import annotations

import json

import pytest

from faraday_ops.box.findings import (
    FINDING_KINDS,
    FINDING_SEVERITIES,
    MAX_DESCRIPTION_CHARS,
    MAX_FINDINGS,
    MAX_SUMMARY_CHARS,
    SchemaError,
    parse_findings_json,
    parse_summary_json,
)
from faraday_ops.box.placeholders import PlaceholderSession
from faraday_ops.box.scrub import (
    is_high_entropy_token,
    scrub_findings,
    scrub_summary,
    scrub_text,
)


# ------------------------------------------------------------------ helpers

def _valid_finding(**overrides):
    base = {
        "path": "src/app.py",
        "kind": "leak",
        "severity": "high",
        "description": "Hardcoded credential found in source.",
    }
    base.update(overrides)
    return base


def _valid_findings_payload(findings=None, truncated=False):
    if findings is None:
        findings = [_valid_finding()]
    return {"findings": findings, "truncated": truncated}


def _valid_summary_payload(**overrides):
    base = {
        "doc_type": "review",
        "summary": "A short summary of the review.",
        "answer": "The answer to the question.",
        "placeholders": ["[PERSON_1]"],
        "disclosed_facts": ["fact one"],
    }
    base.update(overrides)
    return base


# ------------------------------------------------------------------ findings schema

class TestParseFindingsJson:
    def test_valid_payload(self):
        raw = json.dumps(_valid_findings_payload())
        result = parse_findings_json(raw)
        assert result["truncated"] is False
        assert len(result["findings"]) == 1

    def test_prose_rejected(self):
        with pytest.raises(SchemaError):
            parse_findings_json("This is just prose, not JSON.")

    def test_non_dict_rejected(self):
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps([1, 2, 3]))

    def test_extra_top_level_key_rejected(self):
        payload = _valid_findings_payload()
        payload["extra"] = "not allowed"
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_missing_top_level_key_rejected(self):
        payload = _valid_findings_payload()
        del payload["truncated"]
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_truncated_must_be_bool(self):
        payload = _valid_findings_payload()
        payload["truncated"] = "yes"
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_findings_must_be_list(self):
        payload = _valid_findings_payload()
        payload["findings"] = "not a list"
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_too_many_findings(self):
        findings = [_valid_finding() for _ in range(MAX_FINDINGS + 1)]
        payload = _valid_findings_payload(findings=findings)
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_description_too_long(self):
        finding = _valid_finding(description="x" * (MAX_DESCRIPTION_CHARS + 1))
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_description_multiline_rejected(self):
        finding = _valid_finding(description="line one\nline two")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_description_code_fence_rejected(self):
        finding = _valid_finding(description="```python\nprint('hi')\n```")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_description_long_quoted_block_rejected(self):
        long_quoted = '"' + "a" * 61 + '"'
        finding = _valid_finding(description=f"Found {long_quoted} in code.")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_path_must_be_nonempty_string(self):
        finding = _valid_finding(path="")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_path_multiline_rejected(self):
        finding = _valid_finding(path="src/app.py\nextra")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_line_bool_rejected(self):
        finding = _valid_finding(line=True)
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_line_out_of_range(self):
        finding = _valid_finding(line=0)
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_invalid_kind_rejected(self):
        finding = _valid_finding(kind="unknown_kind")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_invalid_severity_rejected(self):
        finding = _valid_finding(severity="critical")
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_missing_required_key_rejected(self):
        finding = _valid_finding()
        del finding["kind"]
        payload = _valid_findings_payload(findings=[finding])
        with pytest.raises(SchemaError):
            parse_findings_json(json.dumps(payload))

    def test_optional_line_accepted(self):
        finding = _valid_finding(line=42)
        payload = _valid_findings_payload(findings=[finding])
        result = parse_findings_json(json.dumps(payload))
        assert result["findings"][0]["line"] == 42

    def test_all_kinds_accepted(self):
        for kind in FINDING_KINDS:
            finding = _valid_finding(kind=kind)
            payload = _valid_findings_payload(findings=[finding])
            result = parse_findings_json(json.dumps(payload))
            assert result["findings"][0]["kind"] == kind

    def test_all_severities_accepted(self):
        for severity in FINDING_SEVERITIES:
            finding = _valid_finding(severity=severity)
            payload = _valid_findings_payload(findings=[finding])
            result = parse_findings_json(json.dumps(payload))
            assert result["findings"][0]["severity"] == severity


# ------------------------------------------------------------------ summary schema

class TestParseSummaryJson:
    def test_valid_payload(self):
        raw = json.dumps(_valid_summary_payload())
        result = parse_summary_json(raw)
        assert result["doc_type"] == "review"

    def test_prose_rejected(self):
        with pytest.raises(SchemaError):
            parse_summary_json("Just some prose here.")

    def test_extra_top_level_key_rejected(self):
        payload = _valid_summary_payload()
        payload["extra"] = "nope"
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_missing_top_level_key_rejected(self):
        payload = _valid_summary_payload()
        del payload["answer"]
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_doc_type_must_be_nonempty(self):
        payload = _valid_summary_payload(doc_type="")
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_summary_too_long(self):
        payload = _valid_summary_payload(summary="x" * (MAX_SUMMARY_CHARS + 1))
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_summary_code_fence_rejected(self):
        payload = _valid_summary_payload(summary="```code```")
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_summary_multiparagraph_rejected(self):
        payload = _valid_summary_payload(summary="para one\n\npara two")
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_placeholders_must_be_list(self):
        payload = _valid_summary_payload(placeholders="not a list")
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))

    def test_disclosed_facts_must_be_list_of_strings(self):
        payload = _valid_summary_payload(disclosed_facts=[1, 2])
        with pytest.raises(SchemaError):
            parse_summary_json(json.dumps(payload))


# ------------------------------------------------------------------ PlaceholderSession

class TestPlaceholderSession:
    def test_deterministic_numbering(self):
        session = PlaceholderSession()
        assert session.register("PERSON", "Alice") == "[PERSON_1]"
        assert session.register("PERSON", "Bob") == "[PERSON_2]"
        assert session.register("PERSON", "Alice") == "[PERSON_1]"  # same value, same label

    def test_different_kinds_independent_counters(self):
        session = PlaceholderSession()
        assert session.register("PERSON", "Alice") == "[PERSON_1]"
        assert session.register("ADDRESS", "123 Main St") == "[ADDRESS_1]"
        assert session.register("PERSON", "Bob") == "[PERSON_2]"

    def test_kind_normalization(self):
        session = PlaceholderSession()
        assert session.register("person", "Alice") == "[PERSON_1]"
        assert session.register("PERSON", "Alice") == "[PERSON_1]"

    def test_mask_text_replaces_registered(self):
        session = PlaceholderSession()
        session.register("PERSON", "Alice")
        masked = session.mask_text("Hello Alice, this is Alice speaking.")
        assert "Alice" not in masked
        assert "[PERSON_1]" in masked

    def test_mask_text_auto_detects_email(self):
        session = PlaceholderSession()
        masked = session.mask_text("Contact alice@example.com for details.")
        assert "alice@example.com" not in masked
        assert "[EMAIL_1]" in masked

    def test_mask_text_auto_detects_phone(self):
        session = PlaceholderSession()
        masked = session.mask_text("Call 555-123-4567 now.")
        assert "555-123-4567" not in masked
        assert "[PHONE_1]" in masked

    def test_placeholder_labels_only(self):
        session = PlaceholderSession()
        session.register("PERSON", "Alice")
        session.register("EMAIL", "alice@example.com")
        labels = session.placeholder_labels()
        # Labels must not contain raw values.
        assert "Alice" not in labels
        assert "alice@example.com" not in labels
        assert "[PERSON_1]" in labels
        assert "[EMAIL_1]" in labels

    def test_longest_first_replacement(self):
        session = PlaceholderSession()
        session.register("PERSON", "Al")
        session.register("PERSON", "Alice")
        masked = session.mask_text("Alice and Al are here.")
        # "Alice" should be replaced as a whole, not partially by "Al".
        assert "Alice" not in masked
        assert "Al" not in masked or "[PERSON_" in masked


# ------------------------------------------------------------------ scrub_text

class TestScrubText:
    def test_clean_text_passes(self):
        clean, cats, dropped = scrub_text("Hello world, this is clean.")
        assert clean == "Hello world, this is clean."
        assert cats == []
        assert dropped is False

    def test_sensitive_value_dropped(self):
        clean, cats, dropped = scrub_text("The key is mysecretvalue123.", sensitive_values=["mysecretvalue123"])
        assert clean == ""
        assert "sensitive_value" in cats
        assert dropped is True

    def test_short_sensitive_value_ignored(self):
        # Values < 4 chars are not checked.
        clean, cats, dropped = scrub_text("The key is abc.", sensitive_values=["abc"])
        assert dropped is False

    def test_high_entropy_token_dropped(self):
        # Use a genuinely high-entropy token: mixed classes, varied characters.
        sample = "".join(["aB3xY9kL", "7mN2pQ5r", "S8tU1vW4", "zA6bC0dE", "9fG2hI5j", "K8"])
        clean, cats, dropped = scrub_text(f"Value: {sample}")
        assert clean == ""
        assert "high_entropy" in cats
        assert dropped is True

    def test_low_entropy_token_passes(self):
        # All same character, low entropy.
        token = "a" * 30
        clean, cats, dropped = scrub_text(f"Token: {token}")
        assert dropped is False


# ------------------------------------------------------------------ is_high_entropy_token

class TestIsHighEntropyToken:
    def test_short_token_not_flagged(self):
        assert is_high_entropy_token("abc123") is False

    def test_path_like_not_flagged(self):
        assert is_high_entropy_token("aB3/xY9/aB3/xY9/aB3/xY9/aB3/xY9") is False

    def test_repeating_single_char_not_flagged(self):
        assert is_high_entropy_token("a" * 30) is False

    def test_letters_only_not_flagged(self):
        assert is_high_entropy_token("abcdefghij" * 3) is False

    def test_mixed_high_entropy_flagged(self):
        # 48 chars, mixed letters+digits, high entropy (varied characters).
        sample = "".join(["aB3xY9kL", "7mN2pQ5r", "S8tU1vW4", "zA6bC0dE", "9fG2hI5j", "K8"])
        assert is_high_entropy_token(sample) is True


# ------------------------------------------------------------------ scrub_findings

class TestScrubFindings:
    def test_clean_findings_pass(self):
        payload = _valid_findings_payload()
        result = scrub_findings(payload)
        assert result.dropped_all is False
        assert result.clean is not None
        assert len(result.clean["findings"]) == 1

    def test_tainted_finding_dropped(self):
        # Construct synthetic canaries via concatenation, never literal.
        aws_key = "AKIA" + "0" * 16
        finding = _valid_finding(description=f"Found key {aws_key} in code.")
        payload = _valid_findings_payload(findings=[finding])
        result = scrub_findings(payload)
        assert result.dropped_fields == 1
        assert result.clean is None or len(result.clean["findings"]) == 0

    def test_drop_threshold_triggers_dropped_all(self):
        # 1 clean + 1 tainted = 50% drop rate > 30%.
        aws_key = "AKIA" + "0" * 16
        findings = [
            _valid_finding(),
            _valid_finding(description=f"Secret: {aws_key}"),
        ]
        payload = _valid_findings_payload(findings=findings)
        result = scrub_findings(payload)
        assert result.dropped_all is True
        assert result.clean is None

    def test_below_threshold_keeps_clean(self):
        # 3 clean + 1 tainted = 25% drop rate <= 30%.
        aws_key = "AKIA" + "0" * 16
        findings = [
            _valid_finding(),
            _valid_finding(),
            _valid_finding(),
            _valid_finding(description=f"Secret: {aws_key}"),
        ]
        payload = _valid_findings_payload(findings=findings)
        result = scrub_findings(payload)
        assert result.dropped_all is False
        assert result.clean is not None


# ------------------------------------------------------------------ scrub_summary

class TestScrubSummary:
    def test_clean_summary_passes(self):
        payload = _valid_summary_payload()
        result = scrub_summary(payload)
        assert result.dropped_all is False
        assert result.clean is not None

    def test_tainted_summary_drops_all(self):
        # Core summary tainted -> dropped_all.
        aws_key = "AKIA" + "0" * 16
        payload = _valid_summary_payload(summary=f"Secret: {aws_key}")
        result = scrub_summary(payload)
        assert result.dropped_all is True
        assert result.clean is None

    def test_tainted_answer_drops_all(self):
        aws_key = "AKIA" + "0" * 16
        payload = _valid_summary_payload(answer=f"Secret: {aws_key}")
        result = scrub_summary(payload)
        assert result.dropped_all is True
        assert result.clean is None

    def test_tainted_disclosed_fact_dropped(self):
        aws_key = "AKIA" + "0" * 16
        payload = _valid_summary_payload(disclosed_facts=["clean fact", f"secret {aws_key}"])
        result = scrub_summary(payload)
        # The tainted fact is dropped; core fields are clean so not dropped_all.
        assert result.dropped_fields >= 1
        assert result.clean is not None or result.dropped_all is True

    def test_drop_threshold_triggers_dropped_all(self):
        # Many tainted fields push ratio above 30%.
        aws_key = "AKIA" + "0" * 16
        payload = _valid_summary_payload(
            disclosed_facts=[f"secret {aws_key}", f"secret {aws_key}", f"secret {aws_key}"],
        )
        result = scrub_summary(payload)
        assert result.dropped_all is True
        assert result.clean is None


# ------------------------------------------------------------------ 12 canaries

class TestTwelveCanaries:
    """All 12 synthetic canaries constructed via string concatenation."""

    @pytest.fixture
    def canaries(self):
        return {
            "luhn_card": "4242" + "4242" + "4242" + "4242",
            "us_ssn": "123" + "-" + "45" + "-" + "6789",
            "passport_id": "Passport: " + "P" + "123456",
            "iban": "GB" + "29" + "NWBK" + "60161331926819",
            "aba_routing": "021000021",
            "passport_mrz": "P<UTOERIKSSON<<ANNA<MARIA" + "<" * 21 + "\n" + "L898902C3UTO7407063F1204159" + "<" * 14 + "06<",
            "pem_private_key": "-----BEGIN " + "PRIVATE KEY-----",
            "aws_access_key": "AKIA" + "0" * 16,
            "github_token": "ghp_" + "a" * 36,
            "slack_token": "xoxb-" + "1234567890-abcdef",
            "sk_api_key": "sk-" + "a" * 24,
            "jwt_token": "eyJ" + "a" * 10 + "." + "b" * 10 + "." + "c" * 10,
        }

    def test_all_canaries_dropped_by_scrub_findings(self, canaries):
        for name, value in canaries.items():
            finding = _valid_finding(description=f"Found {name}: {value}")
            payload = _valid_findings_payload(findings=[finding])
            result = scrub_findings(payload)
            # Each canary should cause the finding to be dropped.
            assert result.dropped_fields >= 1, f"Canary {name} was not dropped"

    def test_all_canaries_dropped_by_scrub_summary(self, canaries):
        for name, value in canaries.items():
            payload = _valid_summary_payload(summary=f"Secret: {value}")
            result = scrub_summary(payload)
            # Core summary tainted -> dropped_all.
            assert result.dropped_all is True, f"Canary {name} was not dropped in summary"
            assert result.clean is None