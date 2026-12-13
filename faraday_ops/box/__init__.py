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
from .hooks import PromotionStatus, check_promotion_ready
from .images import IMAGE_EXTENSIONS, ImageInfo, inspect_image, prepare_safe_image
from .install import (
    InstallAction,
    PROFILES,
    get_profile,
    install_box,
    preview_install,
    run_doctor,
    set_profile,
    tool_rungs,
    uninstall_box,
)
from .ocr import OcrResult, PdfExtractResult, extract_pdf_text, ocr_capabilities, ocr_image, render_pdf_page_png
from .placeholders import PlaceholderSession
from .prove import ProofReport, is_proof_stale, render_proof_markdown, run_prove
from .scrub import ScrubResult, scrub_findings, scrub_summary, scrub_text

__all__ = [
    "DEFAULT_BOX_PATHS",
    "DEFAULTS",
    "BoxConfigError",
    "IMAGE_EXTENSIONS",
    "ImageInfo",
    "InstallAction",
    "OcrResult",
    "PdfExtractResult",
    "PlaceholderSession",
    "PROFILES",
    "PromotionStatus",
    "ProofReport",
    "SchemaError",
    "ScrubResult",
    "SNIPPET_TOOLS",
    "check_promotion_ready",
    "dispatch_user_command",
    "extract_pdf_text",
    "get_profile",
    "handle_faraday",
    "handle_fbox",
    "inspect_image",
    "install_box",
    "is_allowed",
    "is_proof_stale",
    "load_box_config",
    "ocr_capabilities",
    "ocr_image",
    "parse_command",
    "parse_findings_json",
    "parse_summary_json",
    "preview_install",
    "prepare_safe_image",
    "record_allow",
    "render_pdf_page_png",
    "render_proof_markdown",
    "render_snippet",
    "run_doctor",
    "run_prove",
    "scrub_findings",
    "scrub_summary",
    "scrub_text",
    "set_profile",
    "tool_rungs",
    "uninstall_box",
    "validate_box_config",
]