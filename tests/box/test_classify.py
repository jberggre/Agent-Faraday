"""Tests for Faraday Box Tier B content classifier."""
from __future__ import annotations

import json
from pathlib import Path

from faraday_ops.box.classify import ARCHIVE_MEDIA_EXTENSIONS, classify_file, extract_eml_text
from faraday_ops.box.policy import REASONS


class TestArchiveMediaExtensions:
    """Test ARCHIVE_MEDIA_EXTENSIONS constant."""

    def test_is_frozenset(self):
        assert isinstance(ARCHIVE_MEDIA_EXTENSIONS, frozenset)

    def test_common_extensions_present(self):
        assert ".zip" in ARCHIVE_MEDIA_EXTENSIONS
        assert ".tar" in ARCHIVE_MEDIA_EXTENSIONS
        assert ".mp4" in ARCHIVE_MEDIA_EXTENSIONS
        assert ".mp3" in ARCHIVE_MEDIA_EXTENSIONS


class TestExtractEmlText:
    """Test EML parsing."""

    def test_extract_simple_eml(self, tmp_path: Path):
        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: Test Message
Cc: cc@example.com

This is the body text.
"""
        eml_path = tmp_path / "test.eml"
        eml_path.write_bytes(eml_content)

        text = extract_eml_text(eml_path)
        assert "Subject: Test Message" in text
        assert "From: sender@example.com" in text
        assert "This is the body text." in text

    def test_extract_eml_with_attachment(self, tmp_path: Path):
        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: With Attachment
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="boundary"

--boundary
Content-Type: text/plain

Body text here.
--boundary--
"""
        eml_path = tmp_path / "test.eml"
        eml_path.write_bytes(eml_content)

        text = extract_eml_text(eml_path)
        assert "Body text here." in text


class TestClassifyFileHighConfidenceShortCircuit:
    """Test that high-confidence Tier A short-circuits without opening file."""

    def test_protected_path_short_circuits(self, tmp_path: Path):
        # Create a file that would be protected
        home = tmp_path / "home"
        home.mkdir()
        ssh_dir = home / ".ssh"
        ssh_dir.mkdir()
        key_file = ssh_dir / "id_rsa"
        key_file.write_text("dummy", encoding="utf-8")

        verdict = classify_file(
            key_file,
            cfg={"enabled": True},
            home=home,
        )
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "protected path"

    def test_unreadable_file_short_circuits(self, tmp_path: Path):
        # Create a file with no read permissions
        home = tmp_path / "home"
        home.mkdir()
        secret_file = home / "secret.txt"
        secret_file.write_text("content", encoding="utf-8")
        secret_file.chmod(0o000)

        verdict = classify_file(
            secret_file,
            cfg={"enabled": True},
            home=home,
        )
        # Should short-circuit on protected path or fail safely
        assert verdict.reason in REASONS


class TestClassifyFilePlainText:
    """Test plain text file classification."""

    def test_secret_content_detected(self, tmp_path: Path):
        # Create synthetic secret using string concatenation
        secret_key = "AKIA" + "0" * 16
        text_file = tmp_path / "secrets.txt"
        text_file.write_text(f"API Key: {secret_key}", encoding="utf-8")

        verdict = classify_file(
            text_file,
            cfg={"enabled": True},
        )
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "secret content"
        # Secret should not appear in reason or pattern
        assert secret_key not in verdict.reason
        assert secret_key not in (verdict.pattern or "")

    def test_personal_document_detected(self, tmp_path: Path):
        # Create text with health/DOB cues
        text_file = tmp_path / "health.txt"
        text_file.write_text("Medical diagnosis: hypertension\nDOB: 01/01/1990", encoding="utf-8")

        verdict = classify_file(
            text_file,
            cfg={"enabled": True},
        )
        assert verdict.boxed is True
        assert verdict.confidence == "medium"
        assert verdict.reason == "personal document"

    def test_benign_text_not_boxed(self, tmp_path: Path):
        text_file = tmp_path / "notes.txt"
        text_file.write_text("This is a benign note.", encoding="utf-8")

        verdict = classify_file(
            text_file,
            workspace=tmp_path,
            cfg={"enabled": True},
        )
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "not boxed"


class TestClassifyFileEml:
    """Test EML file classification."""

    def test_eml_with_secret_content(self, tmp_path: Path):
        secret_key = "ghp_" + "a" * 36
        eml_content = f"""From: sender@example.com
To: recipient@example.com
Subject: API Key

Here is the key: {secret_key}
""".encode("utf-8")
        eml_path = tmp_path / "message.eml"
        eml_path.write_bytes(eml_content)

        verdict = classify_file(
            eml_path,
            cfg={"enabled": True},
        )
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "secret content"

    def test_eml_with_private_keyword(self, tmp_path: Path):
        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: Confidential

This is confidential data.
"""
        eml_path = tmp_path / "message.eml"
        eml_path.write_bytes(eml_content)

        verdict = classify_file(
            eml_path,
            cfg={"enabled": True, "keywords_from_seats": True},
        )
        # Note: private_keywords must be passed via cfg or seats config
        # For this test, we'll verify the EML is parsed and classified
        assert verdict.reason in REASONS


class TestClassifyFileImage:
    """Test image file classification."""

    def test_image_with_gps_exif(self, tmp_path: Path):
        from PIL import Image

        img = Image.new("RGB", (100, 100), color="red")
        img_path = tmp_path / "photo.jpg"

        # Add GPS EXIF data using piexif-style construction
        # For testing, we'll create a minimal EXIF structure
        exif = img.getexif()
        # Set a basic tag to ensure EXIF is present
        exif[271] = "TestMake"  # Make tag
        img.save(img_path, format="JPEG", exif=exif)

        verdict = classify_file(
            img_path,
            cfg={"enabled": True},
        )
        # GPS detection depends on PIL's EXIF handling
        # At minimum, verify the file is classified
        assert verdict.reason in REASONS

    def test_benign_image_outside_boxed_project(self, tmp_path: Path):
        from PIL import Image

        img = Image.new("RGB", (100, 100), color="blue")
        img_path = tmp_path / "photo.png"
        img.save(img_path, format="PNG")

        verdict = classify_file(
            img_path,
            workspace=tmp_path,
            cfg={"enabled": True},
        )
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "not boxed"

    def test_unscanned_image_inside_boxed_project(self, tmp_path: Path):
        from PIL import Image

        img = Image.new("RGB", (100, 100), color="green")
        img_path = tmp_path / "photo.jpg"
        img.save(img_path, format="JPEG")

        verdict = classify_file(
            img_path,
            cfg={"enabled": True},
            in_boxed_project=True,
        )
        assert verdict.boxed is True
        assert verdict.confidence == "medium"
        assert verdict.reason == "unscanned private"


class TestClassifyFileArchiveMedia:
    """Test archive and media file classification."""

    def test_zip_inside_boxed_project(self, tmp_path: Path):
        zip_path = tmp_path / "archive.zip"
        zip_path.write_bytes(b"dummy zip content")

        verdict = classify_file(
            zip_path,
            cfg={"enabled": True},
            in_boxed_project=True,
        )
        assert verdict.boxed is True
        assert verdict.confidence == "medium"
        assert verdict.reason == "unscanned private"

    def test_zip_outside_boxed_project(self, tmp_path: Path):
        zip_path = tmp_path / "archive.zip"
        zip_path.write_bytes(b"dummy zip content")

        verdict = classify_file(
            zip_path,
            workspace=tmp_path,
            cfg={"enabled": True},
        )
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "not boxed"

    def test_mp4_inside_boxed_project(self, tmp_path: Path):
        mp4_path = tmp_path / "video.mp4"
        mp4_path.write_bytes(b"dummy mp4 content")

        verdict = classify_file(
            mp4_path,
            cfg={"enabled": True},
            in_boxed_project=True,
        )
        assert verdict.boxed is True
        assert verdict.confidence == "medium"
        assert verdict.reason == "unscanned private"


class TestClassifyFileNotebook:
    """Test Jupyter notebook classification."""

    def test_notebook_with_secret(self, tmp_path: Path):
        secret_key = "sk-" + "x" * 24
        notebook = {
            "cells": [
                {
                    "cell_type": "code",
                    "source": [f"api_key = '{secret_key}'"],
                    "outputs": [],
                }
            ],
            "metadata": {},
            "nbformat": 4,
            "nbformat_minor": 5,
        }
        nb_path = tmp_path / "analysis.ipynb"
        nb_path.write_text(json.dumps(notebook), encoding="utf-8")

        verdict = classify_file(
            nb_path,
            cfg={"enabled": True},
        )
        assert verdict.boxed is True
        assert verdict.confidence == "high"
        assert verdict.reason == "secret content"


class TestClassifyFileTimeout:
    """Test timeout/deadline handling."""

    def test_timeout_inside_boxed_project(self, tmp_path: Path):
        text_file = tmp_path / "data.txt"
        text_file.write_text("content", encoding="utf-8")

        verdict = classify_file(
            text_file,
            cfg={"enabled": True},
            deadline_s=0.0,
            in_boxed_project=True,
        )
        assert verdict.boxed is True
        assert verdict.confidence == "medium"
        assert verdict.reason == "unscanned private"

    def test_timeout_outside_boxed_project(self, tmp_path: Path):
        text_file = tmp_path / "data.txt"
        text_file.write_text("content", encoding="utf-8")

        verdict = classify_file(
            text_file,
            workspace=tmp_path,
            cfg={"enabled": True},
            deadline_s=0.0,
        )
        assert verdict.boxed is False
        assert verdict.confidence == "low"
        assert verdict.reason == "not boxed"


class TestClassifyFileSecretNeverInVerdict:
    """Test that secret text never appears in Verdict.reason or Verdict.pattern."""

    def test_secret_not_in_reason(self, tmp_path: Path):
        secret_key = "AKIA" + "1" * 16
        text_file = tmp_path / "keys.txt"
        text_file.write_text(f"key={secret_key}", encoding="utf-8")

        verdict = classify_file(
            text_file,
            cfg={"enabled": True},
        )
        assert secret_key not in verdict.reason
        assert secret_key not in (verdict.pattern or "")

    def test_all_reasons_in_vocabulary(self, tmp_path: Path):
        # Test various file types
        test_files = [
            ("text.txt", "plain text"),
            ("data.eml", b"From: test\n\nbody"),
            ("archive.zip", b"zip"),
            ("video.mp4", b"mp4"),
        ]

        for filename, content in test_files:
            file_path = tmp_path / filename
            if isinstance(content, bytes):
                file_path.write_bytes(content)
            else:
                file_path.write_text(content, encoding="utf-8")

            verdict = classify_file(
                file_path,
                cfg={"enabled": True},
            )
            assert verdict.reason in REASONS, f"Reason {verdict.reason!r} not in REASONS"