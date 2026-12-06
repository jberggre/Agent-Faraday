"""Gemini's voices, for an owner who turned them on (`voice.google: true`).

The words are sent to Google, so this speaks only for a run that is known not to be
private. Anything else is refused, and the caller uses the voice on this computer.
"""
from __future__ import annotations

import base64
import binascii
import json
import urllib.error
import urllib.request
from typing import Any

from . import seats
from .persona_names import canonical_persona
from .voice import MAX_SPEAK, MAX_WAV_BYTES, VoiceError

MODEL = "gemini-3.8-flash-lite-tts"
KEY_ENV = "GEMINI_API_KEY"
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
VOICES = {"nebula": "Charon", "sparky": "Puck", "vesper": "Zephyr"}
MAX_REPLY = MAX_WAV_BYTES * 4 // 3 + 4096
TIMEOUT_S = 30.0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any) -> None:
        return None


def _open(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def api_key(cfg: dict[str, Any]) -> str:
    from .workbench.model import resolve_api_key

    return resolve_api_key(cfg, KEY_ENV)


def ready(cfg: dict[str, Any], *, key: str) -> bool:
    section = cfg.get("voice")
    return isinstance(section, dict) and section.get("google") is True and bool(key)


def check(cfg: dict[str, Any], store: Any, run_id: Any, text: Any, *, key: str) -> None:
    """Raise unless these words may be sent to Google."""
    if not ready(cfg, key=key):
        raise VoiceError("Gemini voices are off")
    row = store.run(str(run_id)) if run_id else None
    earlier = store.runs_for_session(str(row.get("session_id") or "")) if row else []
    proven = row is not None and (row.get("budget") or {}).get("private") is False
    private = any(
        (item.get("budget") or {}).get("private") or seats.sensitive(cfg, str(item.get("prompt") or ""))
        for item in [*earlier, *([row] if row else [])]
    )
    if not proven or private or seats.sensitive(cfg, str(text or "")):
        raise VoiceError("private work is spoken only on this computer")


def speak(text: Any, persona: Any, *, key: str, opener: Any = _open, timeout_s: float = TIMEOUT_S) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        raise VoiceError("there is nothing to say")
    if len(text) > MAX_SPEAK:
        raise VoiceError("the text is too long to say at once")
    chosen = VOICES.get(str(canonical_persona(persona)), VOICES["nebula"])
    body = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": chosen}}},
        },
    }
    request = urllib.request.Request(
        URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    try:
        with opener(request, timeout=timeout_s) as response:
            raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ValueError("too large")
        part = json.loads(raw)["candidates"][0]["content"]["parts"][0]["inlineData"]
        audio = base64.b64decode(part["data"], validate=True)
        if not str(part.get("mimeType")).startswith("audio/wav") or not audio.startswith(b"RIFF"):
            raise ValueError("not a recording")
    except urllib.error.HTTPError as exc:
        why = {
            429: "Gemini's free limit is used up for now",
            401: "Google refused the Gemini key",
            403: "Google refused the Gemini key",
        }
        raise VoiceError(why.get(exc.code, "Gemini could not say that")) from None
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, binascii.Error):
        raise VoiceError("Gemini could not say that") from None
    return {"ok": True, "audio_base64": base64.b64encode(audio).decode("ascii"), "mime_type": "audio/wav"}
