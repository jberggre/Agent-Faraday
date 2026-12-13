"""Faraday Box: sandboxed PDF text extraction and OCR."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from faraday_ops.workbench import sandbox


@dataclass(frozen=True)
class PdfExtractResult:
    """Result of PDF text extraction."""
    text: str
    pages_checked: int
    empty_pages: int
    error: str | None = None


@dataclass(frozen=True)
class OcrResult:
    """Result of OCR processing."""
    text: str
    engine: str
    available: bool
    note: str = ""
    error: str | None = None


def ocr_capabilities() -> dict[str, bool | str | None]:
    """Report which OCR and PDF tools are available."""
    return {
        "pdftotext": bool(shutil.which("pdftotext")),
        "pdftoppm": bool(shutil.which("pdftoppm")),
        "tesseract": bool(shutil.which("tesseract")),
        "bwrap": sandbox.available(),
    }


def extract_pdf_text(
    path: Path,
    workspace: Path,
    *,
    max_pages: int = 20,
    allow_unsandboxed: bool = False,
    timeout_s: float = 10.0,
) -> PdfExtractResult:
    """Extract text from a PDF using pdftotext in a read-only sandbox."""
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return PdfExtractResult("", 0, 0, error="missing_pdftotext")
    
    if not allow_unsandboxed and not sandbox.available():
        return PdfExtractResult("", 0, 0, error="no_sandbox")
    
    argv = [pdftotext, "-f", "1", "-l", str(max_pages), "-layout", "-enc", "UTF-8", "-q", str(path), "-"]
    if not allow_unsandboxed:
        argv = sandbox.wrap(argv, workspace, "read-only")
    
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        if result.returncode != 0:
            return PdfExtractResult("", 0, 0, error=f"pdftotext failed: rc={result.returncode}")
        
        # Bound stdout to 2MB
        stdout_bytes = result.stdout[:2_000_000]
        text = stdout_bytes.decode("utf-8", errors="replace")
        
        # Split on form feed to count pages
        pages = text.split("\f")
        pages_checked = len(pages)
        empty_pages = sum(1 for p in pages if not p.strip())
        
        return PdfExtractResult(text, pages_checked, empty_pages)
    except subprocess.TimeoutExpired:
        return PdfExtractResult("", 0, 0, error="timeout")
    except Exception as exc:  # noqa: BLE001
        return PdfExtractResult("", 0, 0, error=str(exc))


def render_pdf_page_png(
    path: Path,
    workspace: Path,
    page: int,
    *,
    dpi: int = 150,
    allow_unsandboxed: bool = False,
    timeout_s: float = 15.0,
) -> bytes | None:
    """Render a single PDF page to PNG using pdftoppm."""
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return None
    
    if not allow_unsandboxed and not sandbox.available():
        return None
    
    argv = [pdftoppm, "-png", "-r", str(dpi), "-f", str(page), "-l", str(page), str(path)]
    if not allow_unsandboxed:
        argv = sandbox.wrap(argv, workspace, "read-only")
    
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        if result.returncode == 0 and result.stdout:
            return result.stdout
        return None
    except (subprocess.TimeoutExpired, Exception):  # noqa: BLE001
        return None


def ocr_image(
    path: Path,
    workspace: Path,
    *,
    mode: str = "auto",
    allow_unsandboxed: bool = False,
    timeout_s: float = 10.0,
) -> OcrResult:
    """Perform OCR on an image using tesseract."""
    if mode == "off":
        return OcrResult(text="", engine="off", available=False, note="ocr disabled")
    
    tesseract = shutil.which("tesseract")
    if mode in ("auto", "tesseract") and tesseract:
        if not allow_unsandboxed and not sandbox.available():
            return OcrResult(text="", engine="none", available=False, note="photos: content not checked")
        
        argv = [tesseract, str(path), "stdout"]
        if not allow_unsandboxed:
            argv = sandbox.wrap(argv, workspace, "read-only")
        
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                timeout=timeout_s,
                check=False,
            )
            if result.returncode == 0:
                text = result.stdout.decode("utf-8", errors="replace")
                return OcrResult(text=text, engine="tesseract", available=True)
            return OcrResult(text="", engine="none", available=False, note="photos: content not checked")
        except (subprocess.TimeoutExpired, Exception):  # noqa: BLE001
            return OcrResult(text="", engine="none", available=False, note="photos: content not checked")
    
    return OcrResult(text="", engine="none", available=False, note="photos: content not checked")