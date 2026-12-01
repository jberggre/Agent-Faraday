"""Hear a short recording and speak a short text, on this computer only.

The recogniser (faster-whisper, `~/.faraday/venvs/voice`) runs in a bubblewrap
sandbox with no network, no home folder and an empty environment, because it
parses audio it did not make. The recording is deleted when it returns.

Text from here is a message the owner could have typed. It never approves
anything: approvals need a press.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import paths

MAX_AUDIO_BYTES = 6 * 1024 * 1024
MAX_TEXT = 8000
TIMEOUT_S = 60.0
MODEL = "whisper-base.en"
SCRIPT = """
import json, sys
from faster_whisper import WhisperModel
model = WhisperModel(sys.argv[1], device="cpu", compute_type="int8", local_files_only=True)
parts, info = model.transcribe(sys.argv[2], language="en", vad_filter=True)
print(json.dumps({"text": " ".join(p.text.strip() for p in parts), "seconds": round(info.duration, 2)}))
"""


MAX_SPEAK = 1500
MAX_WAV_BYTES = 12 * 1024 * 1024
SPEECH_MODEL = "piper-ljspeech-high"
SPEECH_MODEL_FILE = "en_US-ljspeech-high.onnx"
SPEAK_SCRIPT = """
import sys, wave
from piper import PiperVoice
voice = PiperVoice.load(sys.argv[1])
with wave.open(sys.argv[2], "wb") as out:
    voice.synthesize_wav(sys.stdin.read(), out)
"""


class VoiceError(RuntimeError):
    """Safe to show the owner."""


def _home(home: Path | None) -> Path:
    return Path(home) if home is not None else paths.home()


def _engine(home: Path) -> Path:
    return home / "venvs" / "voice" / "bin" / "python"


def _model(home: Path) -> Path:
    return home / "models" / MODEL


def _speech_engine(home: Path) -> Path:
    return home / "venvs" / "speech" / "bin" / "python"


def _speech_model(home: Path) -> Path:
    return home / "models" / SPEECH_MODEL


def _speech_installed(home: Path) -> bool:
    return _speech_engine(home).exists() and (_speech_model(home) / SPEECH_MODEL_FILE).is_file()


def _sandbox() -> list[str]:
    binary = shutil.which("bwrap")
    if binary is None:
        raise VoiceError("voice needs the bubblewrap sandbox")
    argv = [binary, "--die-with-parent", "--new-session", "--unshare-all", "--clearenv"]
    argv += ["--ro-bind", "/usr", "/usr"]
    for link in ("bin", "lib", "lib64"):
        if Path("/", link).is_symlink():
            argv += ["--symlink", os.readlink(Path("/", link)), f"/{link}"]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    return [*argv, "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp", "--setenv", "OMP_NUM_THREADS", "4"]


def status(*, home: Path | None = None) -> dict[str, Any]:
    base = _home(home)
    installed = _engine(base).exists() and (_model(base) / "model.bin").is_file()
    reason = "" if installed else "Local speech recognition is not installed."
    if installed and shutil.which("bwrap") is None:
        installed, reason = False, "Local speech recognition needs the bubblewrap sandbox."
    speak_ready = _speech_installed(base) and shutil.which("bwrap") is not None
    return {
        "ok": True,
        "ready": installed,
        "reason": reason,
        "engine": str(_engine(base)),
        "model": MODEL,
        "speak_ready": speak_ready,
        "speak_model": SPEECH_MODEL,
    }


def command(clip: Path, *, home: Path | None = None, sandbox: bool = True) -> list[str]:
    base = _home(home)
    engine, model = _engine(base), _model(base)
    run = [str(engine), "-c", SCRIPT, str(model), str(clip)]
    if not sandbox:
        return run
    venv = engine.parent.parent
    argv = _sandbox()
    # Fixed names inside, so the owner's folders are not visible even as paths.
    argv += ["--ro-bind", str(venv), "/venv", "--ro-bind", str(model), "/model", "--ro-bind", str(clip), "/clip"]
    return [*argv, "--", "/venv/bin/python", "-I", "-c", SCRIPT, "/model", "/clip"]


def transcribe(
    audio_base64: Any, *, home: Path | None = None, sandbox: bool = True, timeout_s: float = TIMEOUT_S
) -> dict[str, Any]:
    if not isinstance(audio_base64, str) or not audio_base64.strip():
        raise VoiceError("the recording is empty")
    encoded = audio_base64.strip()
    if len(encoded) > MAX_AUDIO_BYTES * 4 // 3 + 4:
        raise VoiceError("the recording is too long")
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise VoiceError("the recording is not valid audio data") from exc
    if not audio:
        raise VoiceError("the recording is empty")
    if len(audio) > MAX_AUDIO_BYTES:
        raise VoiceError("the recording is too long")
    base = _home(home)
    if not (_engine(base).exists() and (_model(base) / "model.bin").is_file()):
        raise VoiceError("Local speech recognition is not installed.")
    with tempfile.TemporaryDirectory(prefix="faraday-voice-") as raw:
        clip = Path(raw) / "clip"
        clip.write_bytes(audio)
        try:
            done = subprocess.run(
                command(clip, home=base, sandbox=sandbox),
                capture_output=True,
                timeout=timeout_s,
                check=False,
                stdin=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            )
        except subprocess.TimeoutExpired as exc:
            raise VoiceError("speech recognition took too long") from exc
        except OSError as exc:
            raise VoiceError(f"could not start speech recognition: {exc}") from exc
    try:
        said = json.loads(done.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1])
        text = said["text"]
        if done.returncode != 0 or not isinstance(text, str):
            raise ValueError("bad reply")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        detail = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        print(f"[faraday] voice: exit {done.returncode} {detail[-1:] or ''}", file=sys.stderr)
        raise VoiceError("could not understand the recording") from exc
    return {"ok": True, "text": text.strip()[:MAX_TEXT], "seconds": said.get("seconds")}


def speak_command(out_dir: Path, *, home: Path | None = None, sandbox: bool = True) -> list[str]:
    base = _home(home)
    engine, model = _speech_engine(base), _speech_model(base)
    if not sandbox:
        return [str(engine), "-c", SPEAK_SCRIPT, str(model / SPEECH_MODEL_FILE), str(out_dir / "speech.wav")]
    argv = _sandbox()
    argv += ["--ro-bind", str(engine.parent.parent), "/venv", "--ro-bind", str(model), "/model"]
    argv += ["--bind", str(out_dir), "/out"]
    return [*argv, "--", "/venv/bin/python", "-I", "-c", SPEAK_SCRIPT, f"/model/{SPEECH_MODEL_FILE}", "/out/speech.wav"]


def speak(
    text: Any, *, home: Path | None = None, sandbox: bool = True, timeout_s: float = TIMEOUT_S
) -> dict[str, Any]:
    """A WAV of `text`. The text goes in on stdin, so it is never in a process list."""
    if not isinstance(text, str) or not text.strip():
        raise VoiceError("there is nothing to say")
    if len(text) > MAX_SPEAK:
        raise VoiceError("the text is too long to say at once")
    base = _home(home)
    if not _speech_installed(base):
        raise VoiceError("Faraday's voice is not installed.")
    with tempfile.TemporaryDirectory(prefix="faraday-speech-") as raw:
        out_dir = Path(raw)
        try:
            done = subprocess.run(
                speak_command(out_dir, home=base, sandbox=sandbox),
                input=text.encode("utf-8"),
                capture_output=True,
                timeout=timeout_s,
                check=False,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            )
        except subprocess.TimeoutExpired as exc:
            raise VoiceError("speaking took too long") from exc
        except OSError as exc:
            raise VoiceError(f"could not start the voice: {exc}") from exc
        wav = out_dir / "speech.wav"
        data = b""
        if done.returncode == 0 and wav.is_file() and not wav.is_symlink() and wav.stat().st_size <= MAX_WAV_BYTES:
            data = wav.read_bytes()
    if not data.startswith(b"RIFF"):
        detail = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        print(f"[faraday] voice: exit {done.returncode} {detail[-1:] or ''}", file=sys.stderr)
        raise VoiceError("could not say that")
    return {"ok": True, "audio_base64": base64.b64encode(data).decode("ascii"), "mime_type": "audio/wav"}
