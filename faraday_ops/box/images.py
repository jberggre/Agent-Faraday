"""Faraday Box: sandboxed image inspection and EXIF-stripping preparation."""
from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic"})


@dataclass(frozen=True)
class ImageInfo:
    """Metadata about an image file."""
    width: int
    height: int
    format: str
    has_gps_exif: bool
    exif_present: bool
    error: str | None = None


def inspect_image(path: Path) -> ImageInfo:
    """Open an image and extract EXIF metadata without raising on corrupt files."""
    try:
        with Image.open(path) as img:
            width, height = img.size
            fmt = img.format or ""
            exif = img.getexif()
            exif_present = bool(exif)
            has_gps_exif = False
            if exif_present:
                # GPS IFD tag is 34853 (0x8825)
                if 34853 in exif:
                    has_gps_exif = True
                elif hasattr(exif, "get_ifd"):
                    try:
                        gps_ifd = exif.get_ifd(34853)
                        if gps_ifd:
                            has_gps_exif = True
                    except (KeyError, AttributeError):
                        pass
            return ImageInfo(width, height, fmt, has_gps_exif, exif_present)
    except Exception as exc:  # noqa: BLE001
        return ImageInfo(0, 0, "", False, False, error=str(exc))


def prepare_safe_image(
    path: Path,
    *,
    max_bytes: int = 1_500_000,
    max_dim: int = 1600,
) -> bytes:
    """Open an image, strip all metadata, downscale, and encode as clean PNG/JPEG."""
    with Image.open(path) as img:
        # Convert to RGB or RGBA to ensure clean pixel data without metadata
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        
        # Downscale proportionally if needed
        width, height = img.size
        if max(width, height) > max_dim:
            ratio = max_dim / max(width, height)
            new_width = int(width * ratio)
            new_height = int(height * ratio)
            img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
        
        # Encode as PNG first (lossless, no EXIF)
        output = io.BytesIO()
        img.save(output, format="PNG")
        result = output.getvalue()

        # If still too large, convert RGBA -> RGB (JPEG cannot store alpha) and try decreasing quality
        if len(result) > max_bytes:
            jpeg_img = img.convert("RGB") if img.mode != "RGB" else img
            for quality in (95, 90, 85, 80, 75, 70, 65, 60):
                output = io.BytesIO()
                jpeg_img.save(output, format="JPEG", quality=quality)
                result = output.getvalue()
                if len(result) <= max_bytes:
                    break

            # If still too large, downscale further
            width, height = jpeg_img.size
            while len(result) > max_bytes and max(width, height) > 100:
                ratio = 0.9
                new_width = int(width * ratio)
                new_height = int(height * ratio)
                jpeg_img = jpeg_img.resize((new_width, new_height), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                jpeg_img.save(output, format="JPEG", quality=75)
                result = output.getvalue()
                width, height = jpeg_img.size

        return result