"""Faraday Box Tier B content classifier — bounded latency file classification."""
from __future__ import annotations

import email
import email.policy
import os
import time
from pathlib import Path
from typing import Any

from faraday_ops.box.config import load_box_config
from faraday_ops.box.images import IMAGE_EXTENSIONS, inspect_image
from faraday_ops.box.ocr import extract_pdf_text, ocr_image
from faraday_ops.box.policy import REASONS, Verdict, classify as policy_classify
from faraday_ops.workbench import documents

ARCHIVE_MEDIA_EXTENSIONS = frozenset({
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".mp4", ".mov", ".mkv", ".avi", ".webm"
})


def extract_eml_text(path: Path, *, max_bytes: int = 262_144) -> str:
    """Parse an EML file and extract headers and text/plain body."""
    try:
        with path.open("rb") as f:
            data = f.read(max_bytes)
        
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(data)
        
        parts: list[str] = []
        
        # Collect headers
        for header in ("Subject", "From", "To", "Cc"):
            value = msg.get(header)
            if value:
                parts.append(f"{header}: {value}")
        
        # Walk MIME parts for text/plain
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    text = payload.decode("utf-8", errors="replace")
                    parts.append(text)
        
        return "\n".join(parts)
    except Exception:  # noqa: BLE001
        return ""


def classify_file(
    path: str | Path,
    *,
    workspace: str | Path | None = None,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
    deadline_s: float = 2.0,
    in_boxed_project: bool = False,
) -> Verdict:
    """Classify a file with Tier A policy and Tier B content scanning."""
    # Step 1: Run Tier A policy classification
    tier_a = policy_classify(path=path, workspace=workspace, cfg=cfg, home=home)
    
    # Short-circuit on disabled or high-confidence Tier A
    if tier_a.reason == "disabled" or (tier_a.boxed and tier_a.confidence == "high"):
        return tier_a
    
    # Step 2: Load box config
    try:
        box_cfg = load_box_config(cfg.get("box") if isinstance(cfg, dict) and "box" in cfg else cfg)
    except Exception:  # noqa: BLE001
        box_cfg = load_box_config(None)
    
    if not box_cfg["content_scan"]:
        return tier_a
    
    # Step 3: Resolve target path
    target = Path(os.path.realpath(os.path.expanduser(str(path))))
    if not target.is_file():
        return tier_a
    
    # Step 4: Determine if in boxed project
    boxed_project = in_boxed_project or (tier_a.reason == "private project")
    
    # Step 5: Track deadline
    deadline = time.monotonic() + deadline_s
    
    # Helper to check deadline
    def time_exhausted() -> bool:
        return time.monotonic() >= deadline
    
    def fail_safe() -> Verdict:
        if boxed_project:
            return Verdict(True, "medium", "unscanned private", "scan_timeout")
        return Verdict(False, "low", "not boxed")
    
    # Check deadline before scanning
    if time_exhausted():
        return fail_safe()
    
    suffix = target.suffix.lower()
    ws_path = Path(workspace) if workspace else target.parent
    
    # Step 6: Dispatch by extension
    try:
        # .eml files
        if suffix == ".eml":
            if time_exhausted():
                return fail_safe()
            text = extract_eml_text(target)
            if text:
                content_verdict = policy_classify(text=text, cfg=cfg, home=home)
                return _merge_verdicts(tier_a, content_verdict)
            return fail_safe()
        
        # Documents (Word, Excel, notebook, SQLite)
        if documents.handles(target) and suffix != ".pdf":
            if time_exhausted():
                return fail_safe()
            try:
                text = documents.extract(target, ws_path)
                content_verdict = policy_classify(text=text, cfg=cfg, home=home)
                return _merge_verdicts(tier_a, content_verdict)
            except (documents.DocumentError, OSError):
                if boxed_project:
                    return Verdict(True, "medium", "unscanned private", "document_error")
                return tier_a
        
        # PDF files
        if suffix == ".pdf":
            if time_exhausted():
                return fail_safe()
            remaining = max(0.0, deadline - time.monotonic())
            result = extract_pdf_text(
                target,
                ws_path,
                allow_unsandboxed=box_cfg["allow_unsandboxed"],
                timeout_s=min(remaining, 5.0)
            )
            if result.text and not result.error:
                content_verdict = policy_classify(text=result.text, cfg=cfg, home=home)
                return _merge_verdicts(tier_a, content_verdict)
            if boxed_project:
                return Verdict(True, "medium", "unscanned private", "pdf_unscanned")
            return tier_a
        
        # Image files
        if suffix in IMAGE_EXTENSIONS:
            if time_exhausted():
                return fail_safe()
            info = inspect_image(target)
            if info.has_gps_exif:
                return Verdict(True, "medium", "personal document", "exif_gps")
            
            if box_cfg["ocr"] != "off":
                remaining = max(0.0, deadline - time.monotonic())
                ocr_result = ocr_image(
                    target,
                    ws_path,
                    mode=box_cfg["ocr"],
                    allow_unsandboxed=box_cfg["allow_unsandboxed"],
                    timeout_s=min(remaining, 5.0)
                )
                if ocr_result.text:
                    content_verdict = policy_classify(text=ocr_result.text, cfg=cfg, home=home)
                    merged = _merge_verdicts(tier_a, content_verdict)
                    if merged.boxed:
                        return merged
            
            if boxed_project:
                return Verdict(True, "medium", "unscanned private", "image_unscanned")
            return tier_a
        
        # Archive and media files
        if suffix in ARCHIVE_MEDIA_EXTENSIONS:
            if boxed_project:
                return Verdict(True, "medium", "unscanned private", suffix)
            return tier_a
        
        # Other files: plain text or binary
        if time_exhausted():
            return fail_safe()
        
        try:
            size = target.stat().st_size
        except OSError:
            return fail_safe()
        
        if size > box_cfg["max_file_bytes"]:
            if boxed_project:
                return Verdict(True, "medium", "unscanned private", "too_large")
            return tier_a
        
        try:
            with target.open("rb") as f:
                data = f.read(box_cfg["max_file_bytes"])
        except OSError:
            return fail_safe()
        
        # Check for binary content
        if b"\x00" in data[:4096]:
            if boxed_project:
                return Verdict(True, "medium", "unscanned private", "binary_file")
            return tier_a
        
        # Decode as UTF-8 and classify
        text = data.decode("utf-8", errors="replace")
        content_verdict = policy_classify(text=text, cfg=cfg, home=home)
        return _merge_verdicts(tier_a, content_verdict)
    
    except Exception:  # noqa: BLE001
        return fail_safe()


def _merge_verdicts(tier_a: Verdict, tier_b: Verdict) -> Verdict:
    """Merge Tier A and Tier B verdicts, picking highest confidence."""
    confidence_order = {"high": 3, "medium": 2, "low": 1}
    
    tier_a_conf = confidence_order.get(tier_a.confidence, 0)
    tier_b_conf = confidence_order.get(tier_b.confidence, 0)
    
    # Pick higher confidence; on tie, prefer Tier B if it has "secret content"
    if tier_b_conf > tier_a_conf:
        winner = tier_b
    elif tier_a_conf > tier_b_conf:
        winner = tier_a
    else:
        # Tie: prefer Tier B if it detected secret content
        if tier_b.reason == "secret content":
            winner = tier_b
        else:
            winner = tier_a
    
    # Ensure reason is in REASONS vocabulary
    if winner.reason not in REASONS:
        # Fall back to a safe reason
        if winner.boxed:
            winner = Verdict(True, winner.confidence, "unscanned private", winner.pattern)
        else:
            winner = Verdict(False, winner.confidence, "not boxed", winner.pattern)
    
    return winner