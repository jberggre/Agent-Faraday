"""Faraday Box: sandboxed file review and policy enforcement."""
from __future__ import annotations

from .commands import (
    SNIPPET_TOOLS,
    dispatch_user_command,
    handle_faraday,
    handle_fbox,
    is_allowed,
    parse_command,
    record_allow,
    render_snippet,
)
from .config import (
    DEFAULT_BOX_PATHS,
    DEFAULTS,
    BoxConfigError,
    load_box_config,
    validate_box_config,
)
from .findings import SchemaError, parse_findings_json, parse_summary_json
from .images import IMAGE_EXTENSIONS, ImageInfo, inspect_image, prepare_safe_image
from .ocr import OcrResult, PdfExtractResult, extract_pdf_text, ocr_capabilities, ocr_image, render_pdf_page_png
from .placeholders import PlaceholderSession
from .scrub import ScrubResult, scrub_findings, scrub_summary, scrub_text

__all__ = [
    "DEFAULT_BOX_PATHS",
    "DEFAULTS",
    "BoxConfigError",
    "IMAGE_EXTENSIONS",
    "ImageInfo",
    "OcrResult",
    "PdfExtractResult",
    "PlaceholderSession",
    "SchemaError",
    "ScrubResult",
    "SNIPPET_TOOLS",
    "dispatch_user_command",
    "extract_pdf_text",
    "handle_faraday",
    "handle_fbox",
    "inspect_image",
    "is_allowed",
    "load_box_config",
    "ocr_capabilities",
    "ocr_image",
    "parse_command",
    "parse_findings_json",
    "parse_summary_json",
    "prepare_safe_image",
    "record_allow",
    "render_pdf_page_png",
    "render_snippet",
    "scrub_findings",
    "scrub_summary",
    "scrub_text",
    "validate_box_config",
]