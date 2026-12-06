"""Face mode setting for Faraday.

Controls which face renderer is active:
- ``"nebula"`` — the new Nebula art (default)
- ``"sparky"`` — the Sparky electric persona
- ``"vesper"`` — the Vesper nocturnal persona
- ``"helix"`` — the legacy Helix field

The setting is stored in config.yaml under ``ui.face`` and can be overridden by
the environment variable ``FARADAY_FACE``. Invalid values fall back to the
default without crashing.
"""
from __future__ import annotations

import os
from typing import Literal

from .persona_names import canonical_persona

FaceMode = Literal["nebula", "sparky", "vesper", "helix"]

DEFAULT_FACE_MODE: FaceMode = "nebula"
_DEFAULT_FACE: FaceMode = "nebula"
_VALID_FACES: frozenset[str] = frozenset(("nebula", "sparky", "vesper", "helix"))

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
    env = canonical_persona(os.environ.get("FARADAY_FACE", "").strip().lower())
    if env in VALID_FACES:
        return env  # type: ignore[return-value]

    if cfg is not None:
        ui_cfg = cfg.get("ui") or {}
        if isinstance(ui_cfg, dict):
            face_val = canonical_persona(str(ui_cfg.get("face", "")).strip().lower())
            if face_val in VALID_FACES:
                return face_val  # type: ignore[return-value]

    return DEFAULT_FACE
