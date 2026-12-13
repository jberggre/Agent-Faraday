"""Tests for shared safety patterns module."""

from __future__ import annotations

from faraday_ops.safety.patterns import (
    DOB_PATTERN,
    KEY_PATTERNS,
    MRZ_PATTERN,
    aba_routing_valid,
    iban_valid,
    luhn_valid,
    scan_text_patterns,
)
from faraday_ops.safety.outbound_guard import scan_outbound


class TestLuhnValid:
    """Test Luhn credit card validation."""

    def test_valid_cards(self):
        assert luhn_valid("4242424242424242") is True
        assert luhn_valid("378282246310005") is True
        assert luhn_valid("4242-4242-4242-4242") is True
        assert luhn_valid("4242 4242 4242 4242") is True

    def test_invalid_cards(self):
        assert luhn_valid("4242424242424243") is False
        assert luhn_valid("12345") is False
        assert luhn_valid("0000000000000") is False
        assert luhn_valid("12345678901234567890") is False  # too long


class TestIBAN:
    """Test IBAN validation."""

    def test_valid_iban(self):
        # GB29NWBK60161331926819 - valid UK IBAN (NatWest)
        assert iban_valid("GB29NWBK60161331926819") is True
        # DE89370400440532013000 - valid German IBAN
        assert iban_valid("DE89370400440532013000") is True
        # With spaces
        assert iban_valid("GB29 NWBK 6016 1331 9268 19") is True

    def test_invalid_iban(self):
        assert iban_valid("GB82WEST12345689876544") is False  # wrong checksum
        assert iban_valid("XX82WEST12345689876543") is False  # invalid country
        assert iban_valid("GB82WEST1234568987654") is False  # too short
        assert iban_valid("12345678901234567890123456789012") is False  # no country code


class TestABARouting:
    """Test ABA routing number validation."""

    def test_valid_routing(self):
        # 021000021 - JPMorgan Chase (valid prefix 02)
        assert aba_routing_valid("021000021") is True
        # 011000015 - Bank of America (valid prefix 01)
        assert aba_routing_valid("011000015") is True
        # 121000248 - Wells Fargo (valid prefix 12)
        assert aba_routing_valid("121000248") is True

    def test_invalid_routing(self):
        assert aba_routing_valid("021000022") is False  # wrong checksum
        assert aba_routing_valid("131000021") is False  # invalid prefix (13 not in valid ranges)
        assert aba_routing_valid("123456789") is False  # wrong checksum
        assert aba_routing_valid("02100002") is False  # too short
        assert aba_routing_valid("0210000211") is False  # too long


class TestMRZPattern:
    """Test MRZ pattern matching."""

    def test_valid_mrz(self):
        # Two-line MRZ with < padding (44 chars per line)
        mrz = "P<UTOERIKSSON<<ANNA<MARIA<<<<<<<<<<<<<<<<<<<\nL898902C3UTO7407063F1204159<<<<<<<<<<<<<<06<"
        assert MRZ_PATTERN.search(mrz) is not None

    def test_invalid_mrz(self):
        # Single line
        assert MRZ_PATTERN.search("P<UTOERIKSSON<<ANNA<MARIA") is None
        # Wrong length
        assert MRZ_PATTERN.search("P<UTOERIKSSON<<ANNA<MARIA\nL898902C3UTO7407063F1204159") is None


class TestDOBPattern:
    """Test DOB pattern matching."""

    def test_valid_dob(self):
        assert DOB_PATTERN.search("DOB: 01/01/1990") is not None
        assert DOB_PATTERN.search("date of birth: 1990-01-01") is not None
        assert DOB_PATTERN.search("birth date = 01.01.1990") is not None

    def test_invalid_dob(self):
        assert DOB_PATTERN.search("no date here") is None
        assert DOB_PATTERN.search("DOB: invalid") is None


class TestKeyPatterns:
    """Test API key and credential patterns."""

    def test_pem_private_key(self):
        pat = dict(KEY_PATTERNS)["pem_private_key"]
        assert pat.search("-----BEGIN " + "RSA PRIVATE KEY-----") is not None
        assert pat.search("-----BEGIN " + "PRIVATE KEY-----") is not None
        assert pat.search("not a key") is None

    def test_aws_access_key(self):
        pat = dict(KEY_PATTERNS)["aws_access_key"]
        assert pat.search("AKIA" + "IOSFODNN7EXAMPLE") is not None
        assert pat.search("AKIA" + "1234567890ABCDEF") is not None
        assert pat.search("not an aws key") is None

    def test_github_token(self):
        pat = dict(KEY_PATTERNS)["github_token"]
        assert pat.search("ghp_" + "a" * 36) is not None
        assert pat.search("gho_" + "b" * 36) is not None
        assert pat.search("not a github token") is None

    def test_slack_token(self):
        pat = dict(KEY_PATTERNS)["slack_token"]
        assert pat.search("xoxb-" + "1234567890-abcdefghij") is not None
        assert pat.search("xoxp-" + "abcdefghijklmnop") is not None
        assert pat.search("not a slack token") is None

    def test_sk_api_key(self):
        pat = dict(KEY_PATTERNS)["sk_api_key"]
        assert pat.search("sk-" + "a" * 24) is not None
        assert pat.search("sk-" + "1234567890abcdefghijklmnop") is not None
        assert pat.search("not an sk key") is None

    def test_jwt_token(self):
        pat = dict(KEY_PATTERNS)["jwt_token"]
        assert pat.search("eyJ" + "a" * 10 + "." + "b" * 10 + "." + "c" * 10) is not None
        assert pat.search("not a jwt") is None


class TestScanTextPatterns:
    """Test unified pattern scanner."""

    def test_high_categories(self):
        # Luhn card
        high, medium = scan_text_patterns("Card: 4242424242424242")
        assert "luhn_card" in high

        # SSN
        high, medium = scan_text_patterns("SSN: 123-45-6789")
        assert "us_ssn" in high

        # Passport
        high, medium = scan_text_patterns("Passport: P123456")
        assert "passport_id" in high

        # IBAN
        high, medium = scan_text_patterns("IBAN: GB29NWBK60161331926819")
        assert "iban" in high

        # ABA routing
        high, medium = scan_text_patterns("Routing: 021000021")
        assert "aba_routing" in high

        # MRZ
        mrz = "P<UTOERIKSSON<<ANNA<MARIA<<<<<<<<<<<<<<<<<<<\nL898902C3UTO7407063F1204159<<<<<<<<<<<<<<06<"
        high, medium = scan_text_patterns(mrz)
        assert "passport_mrz" in high

        # API keys
        high, medium = scan_text_patterns("-----BEGIN " + "PRIVATE KEY-----")
        assert "pem_private_key" in high

        high, medium = scan_text_patterns("AKIA" + "IOSFODNN7EXAMPLE")
        assert "aws_access_key" in high

    def test_medium_categories(self):
        # Health
        high, medium = scan_text_patterns("Patient has hypertension")
        assert "health_details" in medium

        # Financial
        high, medium = scan_text_patterns("Bank routing number needed")
        assert "financial_details" in medium

        # DOB
        high, medium = scan_text_patterns("DOB: 01/01/1990")
        assert "dob_personal" in medium

    def test_clean_text(self):
        high, medium = scan_text_patterns("Hello world, this is clean text")
        assert high == ()
        assert medium == ()


class TestOutboundGuardIntegration:
    """Verify outbound_guard still works after refactor."""

    def test_scan_outbound_still_blocks(self):
        # Luhn card
        res = scan_outbound("Card: 4242424242424242")
        assert res.blocked is True
        assert "luhn_card" in res.patterns

        # SSN
        res = scan_outbound("SSN: 123-45-6789")
        assert res.blocked is True
        assert "us_ssn" in res.patterns

        # Health
        res = scan_outbound("Patient has hypertension")
        assert res.blocked is True
        assert "health_details" in res.patterns

    def test_scan_outbound_allows_clean(self):
        res = scan_outbound("Clean text with no sensitive data")
        assert res.blocked is False
        assert res.patterns == ()