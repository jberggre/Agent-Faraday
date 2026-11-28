"""Face mode setting for Faraday.

Controls which face renderer is active:
- ``"nebula"`` — the new Nebula art (default)
- ``"buddy"`` — the Buddy electric persona
- ``"vesper"`` — the Vesper nocturnal persona
- ``"helix"`` — the legacy Helix field

The setting is stored in config.yaml under ``ui.face`` and can be overridden by
the environment variable ``FARADAY_FACE``. Invalid values fall back to the
default without crashing.
"""
from __future__ import annotations

import os
from typing import Literal

FaceMode = Literal["nebula", "buddy", "vesper", "helix"]

DEFAULT_FACE_MODE: FaceMode = "nebula"
_DEFAULT_FACE: FaceMode = "nebula"
_VALID_FACES: frozenset[str] = frozenset(("nebula", "buddy", "vesper", "helix"))

# Aliases for the public API
DEFAULT_FACE = _DEFAULT_FACE
VALID_FACES = _VALID_FACES


def get_face_setting(cfg: dict | None = None) -> FaceMode:
    """Get the current face mode from config or environment.

    Priority:
    1. Environment variable ``FARADAY_FACE``
    2. Config value ``ui.face``
    3. Default ``"nebula"``
    """
    env = os.environ.get("FARADAY_FACE", "").strip().lower()
    if env in VALID_FACES:
        return env  # type: ignore[return-value]

    if cfg is not None:
        ui_cfg = cfg.get("ui") or {}
        if isinstance(ui_cfg, dict):
            face_val = str(ui_cfg.get("face", "")).strip().lower()
            if face_val in VALID_FACES:
                return face_val  # type: ignore[return-value]

    return DEFAULT_FACE


def set_face_mode(cfg: dict, mode: FaceMode) -> None:
    """Set the face mode in the config under ``ui.face``."""
    if mode not in VALID_FACES:
        raise ValueError(f"invalid face mode: {mode!r}; must be one of {sorted(VALID_FACES)}")

    if "ui" not in cfg:
        cfg["ui"] = {}
    cfg["ui"]["face"] = mode


def is_nebula_face(cfg: dict | None = None) -> bool:
    """Return True if the nebula face renderer should be active."""
    return get_face_setting(cfg) == "nebula"
