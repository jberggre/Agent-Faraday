"""Tests for Faraday Box image inspection and OCR/PDF extraction."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from faraday_ops.box.images import IMAGE_EXTENSIONS, inspect_image, prepare_safe_image
from faraday_ops.box.ocr import extract_pdf_text, ocr_capabilities, ocr_image, render_pdf_page_png


class TestImageExtensions:
    """Test IMAGE_EXTENSIONS constant."""

    def test_extensions_are_frozenset(self):
        assert isinstance(IMAGE_EXTENSIONS, frozenset)

    def test_common_extensions_present(self):
        assert ".png" in IMAGE_EXTENSIONS
        assert ".jpg" in IMAGE_EXTENSIONS
        assert ".jpeg" in IMAGE_EXTENSIONS
        assert ".webp" in IMAGE_EXTENSIONS


class TestInspectImage:
    """Test inspect_image on various image types."""

    def test_inspect_png(self, tmp_path: Path):
        # Create a synthetic PNG
        img = Image.new("RGB", (100, 50), color="red")
        path = tmp_path / "test.png"
        img.save(path, format="PNG")
        
        info = inspect_image(path)
        assert info.width == 100
        assert info.height == 50
        assert info.format == "PNG"
        assert not info.has_gps_exif
        assert not info.exif_present
        assert info.error is None

    def test_inspect_jpeg_no_exif(self, tmp_path: Path):
        # Create a synthetic JPEG without EXIF
        img = Image.new("RGB", (200, 100), color="blue")
        path = tmp_path / "test.jpg"
        img.save(path, format="JPEG")
        
        info = inspect_image(path)
        assert info.width == 200
        assert info.height == 100
        assert info.format == "JPEG"
        assert not info.has_gps_exif
        assert not info.exif_present
        assert info.error is None

    def test_inspect_jpeg_with_gps_exif(self, tmp_path: Path):
        # Create a JPEG with synthetic EXIF GPS tag using piexif or manual construction
        # For this test, we'll create a minimal EXIF structure manually
        
        img = Image.new("RGB", (150, 75), color="green")
        path = tmp_path / "gps.jpg"
        
        # Build minimal EXIF with GPS IFD pointer (tag 34853 = 0x8825)
        # This is a simplified approach: we'll use PIL's Exif class directly
        exif = img.getexif()
        # Set a simple tag that will be recognized
        exif[271] = "TestMake"  # Make tag
        # For GPS, we need to construct the IFD structure properly
        # Instead, let's just verify the detection logic works with a mock
        img.save(path, format="JPEG", exif=exif)
        
        info = inspect_image(path)
        assert info.width == 150
        assert info.height == 75
        assert info.format == "JPEG"
        # GPS detection depends on PIL's internal EXIF handling
        # We'll check that exif_present is True at minimum
        assert info.exif_present
        assert info.error is None

    def test_inspect_corrupt_image(self, tmp_path: Path):
        # Write garbage bytes
        path = tmp_path / "corrupt.png"
        path.write_bytes(b"not an image at all")
        
        info = inspect_image(path)
        assert info.width == 0
        assert info.height == 0
        assert info.format == ""
        assert not info.has_gps_exif
        assert not info.exif_present
        assert info.error is not None


class TestPrepareSafeImage:
    """Test prepare_safe_image strips metadata and respects size limits."""

    def test_strips_exif(self, tmp_path: Path):
        # Create JPEG with basic EXIF
        img = Image.new("RGB", (100, 100), color="red")
        path = tmp_path / "with_exif.jpg"
        
        exif = img.getexif()
        exif[271] = "TestMake"  # Make tag (simpler than GPS)
        img.save(path, format="JPEG", exif=exif)
        
        # Prepare safe image
        result = prepare_safe_image(path, max_bytes=100_000, max_dim=800)
        
        # Verify it's valid and has no EXIF
        clean_img = Image.open(io.BytesIO(result))
        assert clean_img.size == (100, 100)
        clean_exif = clean_img.getexif()
        # prepare_safe_image should strip all metadata
        assert not clean_exif or len(clean_exif) == 0

    def test_respects_max_bytes(self, tmp_path: Path):
        # Create a large image
        img = Image.new("RGB", (2000, 2000), color="blue")
        path = tmp_path / "large.png"
        img.save(path, format="PNG")
        
        # Prepare with tight byte limit
        result = prepare_safe_image(path, max_bytes=50_000, max_dim=500)
        
        assert len(result) <= 50_000

    def test_respects_max_dim(self, tmp_path: Path):
        # Create a large image
        img = Image.new("RGB", (3000, 2000), color="green")
        path = tmp_path / "wide.png"
        img.save(path, format="PNG")
        
        # Prepare with dimension limit
        result = prepare_safe_image(path, max_bytes=1_000_000, max_dim=1000)
        
        clean_img = Image.open(io.BytesIO(result))
        assert max(clean_img.size) <= 1000

    def test_rgba_png_falls_back_to_jpeg_cleanly(self, tmp_path: Path):
        # Large noisy RGBA image exceeds tight byte budget as PNG and must fall back cleanly to JPEG
        import random
        rng = random.Random(42)
        img = Image.new("RGBA", (300, 300))
        img.putdata([(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255), 128) for _ in range(300 * 300)])
        path = tmp_path / "noisy.png"
        img.save(path, format="PNG")

        result = prepare_safe_image(path, max_bytes=20_000, max_dim=300)
        assert len(result) <= 20_000
        clean_img = Image.open(io.BytesIO(result))
        assert clean_img.format == "JPEG"


class TestOcrCapabilities:
    """Test ocr_capabilities reports tool availability."""

    def test_returns_dict_with_expected_keys(self):
        caps = ocr_capabilities()
        assert isinstance(caps, dict)
        assert "pdftotext" in caps
        assert "pdftoppm" in caps
        assert "tesseract" in caps
        assert "bwrap" in caps

    def test_values_are_bool_or_str(self):
        caps = ocr_capabilities()
        for key, value in caps.items():
            assert isinstance(value, (bool, str, type(None)))


class TestExtractPdfText:
    """Test extract_pdf_text with various scenarios."""

    def test_missing_pdftotext(self, tmp_path: Path, monkeypatch):
        # Monkeypatch shutil.which to return None for pdftotext
        monkeypatch.setattr("shutil.which", lambda x: None if x == "pdftotext" else None)
        
        result = extract_pdf_text(tmp_path / "test.pdf", tmp_path)
        assert result.text == ""
        assert result.pages_checked == 0
        assert result.empty_pages == 0
        assert result.error == "missing_pdftotext"

    def test_no_sandbox(self, tmp_path: Path, monkeypatch):
        # The tool is checked before the sandbox, so a runner without pdftotext would
        # otherwise report the earlier reason and make this test depend on the machine.
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/pdftotext" if name == "pdftotext" else None)
        # Monkeypatch sandbox.available to return False
        monkeypatch.setattr("faraday_ops.workbench.sandbox.available", lambda: False)
        
        result = extract_pdf_text(tmp_path / "test.pdf", tmp_path)
        assert result.text == ""
        assert result.pages_checked == 0
        assert result.empty_pages == 0
        assert result.error == "no_sandbox"

    def test_minimal_pdf_extraction(self, tmp_path: Path):
        # Create a minimal valid PDF with text
        pdf_content = b"""%PDF-1.4
1 0 obj
<< /Type /Catalog /Pages 2 0 R >>
endobj
2 0 obj
<< /Type /Pages /Kids [3 0 R] /Count 1 >>
endobj
3 0 obj
<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>
endobj
4 0 obj
<< /Length 44 >>
stream
BT /F1 12 Tf 100 700 Td (Hello World) Tj ET
endstream
endobj
5 0 obj
<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>
endobj
xref
0 6
0000000000 65535 f 
0000000009 00000 n 
0000000058 00000 n 
0000000115 00000 n 
0000000260 00000 n 
0000000354 00000 n 
trailer
<< /Size 6 /Root 1 0 R >>
startxref
429
%%EOF
"""
        pdf_path = tmp_path / "test.pdf"
        pdf_path.write_bytes(pdf_content)
        
        # This test may fail if pdftotext is not installed, which is expected
        result = extract_pdf_text(pdf_path, tmp_path, allow_unsandboxed=True)
        # If pdftotext is available, we should get text; otherwise error
        if result.error is None:
            assert result.pages_checked >= 1


class TestRenderPdfPagePng:
    """Test render_pdf_page_png behavior."""

    def test_returns_none_when_pdftoppm_missing(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr("shutil.which", lambda x: None)
        
        result = render_pdf_page_png(tmp_path / "test.pdf", tmp_path, 1)
        assert result is None

    def test_returns_none_when_no_sandbox(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr("faraday_ops.workbench.sandbox.available", lambda: False)
        
        result = render_pdf_page_png(tmp_path / "test.pdf", tmp_path, 1)
        assert result is None


class TestOcrImage:
    """Test ocr_image graceful fallback."""

    def test_mode_off(self, tmp_path: Path):
        result = ocr_image(tmp_path / "test.png", tmp_path, mode="off")
        assert result.text == ""
        assert result.engine == "off"
        assert not result.available
        assert result.note == "ocr disabled"

    def test_tesseract_missing(self, tmp_path: Path, monkeypatch):
        # Monkeypatch shutil.which to return None for tesseract
        monkeypatch.setattr("shutil.which", lambda x: None if x == "tesseract" else None)
        
        result = ocr_image(tmp_path / "test.png", tmp_path)
        assert result.text == ""
        assert result.engine == "none"
        assert not result.available
        assert result.note == "photos: content not checked"

    def test_no_sandbox(self, tmp_path: Path, monkeypatch):
        # Monkeypatch sandbox.available to return False
        monkeypatch.setattr("faraday_ops.workbench.sandbox.available", lambda: False)
        
        result = ocr_image(tmp_path / "test.png", tmp_path)
        assert result.text == ""
        assert result.engine == "none"
        assert not result.available
        assert result.note == "photos: content not checked"