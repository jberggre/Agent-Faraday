"""Faraday Box: sandboxed file review and policy enforcement."""
from __future__ import annotations

from .config import (
    DEFAULT_BOX_PATHS,
    DEFAULTS,
    BoxConfigError,
    load_box_config,
    validate_box_config,
)
from .images import IMAGE_EXTENSIONS, ImageInfo, inspect_image, prepare_safe_image
from .ocr import OcrResult, PdfExtractResult, extract_pdf_text, ocr_capabilities, ocr_image, render_pdf_page_png

__all__ = [
    "DEFAULT_BOX_PATHS",
    "DEFAULTS",
    "BoxConfigError",
    "IMAGE_EXTENSIONS",
    "ImageInfo",
    "OcrResult",
    "PdfExtractResult",
    "extract_pdf_text",
    "inspect_image",
    "load_box_config",
    "ocr_capabilities",
    "ocr_image",
    "prepare_safe_image",
    "render_pdf_page_png",
    "validate_box_config",
]