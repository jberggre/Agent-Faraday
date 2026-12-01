"""Faraday's own voice, made on this computer in a sandbox with no network."""
from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest

from faraday_ops import voice

WAV = "import struct\nopen(out,'wb').write(b'RIFF'+struct.pack('<I',36)+b'WAVEfmt '+b'\\0'*200)"


def fake(tmp_path: Path, body: str) -> dict:
    python = tmp_path / "venvs" / "speech" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!{sys.executable}\nimport sys,os,time\nout=sys.argv[-1]\ntext=sys.stdin.read()\n{body}\n")
    python.chmod(0o755)
    model = tmp_path / "models" / "piper-ljspeech-high"
    model.mkdir(parents=True)
    (model / voice.SPEECH_MODEL_FILE).write_bytes(b"x")
    return {"home": tmp_path, "sandbox": False}


def test_text_becomes_audio(tmp_path):
    out = voice.speak("Hello there.", **fake(tmp_path, WAV))
    assert out["mime_type"] == "audio/wav"
    assert base64.b64decode(out["audio_base64"]).startswith(b"RIFF")


def test_the_text_is_not_on_the_command_line(tmp_path):
    seen = tmp_path / "argv"
    voice.speak("secret words", **fake(tmp_path, f"open({str(seen)!r},'w').write(repr(sys.argv)+text)\n{WAV}"))
    argv, _, text = seen.read_text().rpartition("]")
    assert "secret words" not in argv and text == "secret words"


@pytest.mark.parametrize("bad", ["", "  ", None, 5, "x" * (voice.MAX_SPEAK + 1)])
def test_bad_text_is_refused(tmp_path, bad):
    with pytest.raises(voice.VoiceError):
        voice.speak(bad, **fake(tmp_path, WAV))


@pytest.mark.parametrize("body", ["sys.exit(2)", "pass", "open(out,'wb').write(b'not audio')"])
def test_a_broken_voice_is_a_plain_reason(tmp_path, body):
    with pytest.raises(voice.VoiceError, match="could not"):
        voice.speak("hi", **fake(tmp_path, body))


def test_a_stuck_voice_is_stopped(tmp_path):
    with pytest.raises(voice.VoiceError, match="too long"):
        voice.speak("hi", timeout_s=0.5, **fake(tmp_path, "time.sleep(60)"))


def test_not_installed_says_so(tmp_path):
    with pytest.raises(voice.VoiceError, match="not installed"):
        voice.speak("hi", home=tmp_path)


def test_status_reports_both_halves(tmp_path, monkeypatch):
    monkeypatch.setattr(voice.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert voice.status(home=tmp_path)["speak_ready"] is False
    fake(tmp_path, WAV)
    state = voice.status(home=tmp_path)
    assert state["speak_ready"] is True and state["ready"] is False


def test_the_real_command_is_sandboxed(tmp_path, monkeypatch):
    monkeypatch.setattr(voice.shutil, "which", lambda name: f"/usr/bin/{name}")
    fake(tmp_path, WAV)
    argv = voice.speak_command(tmp_path, home=tmp_path, sandbox=True)
    assert "--unshare-all" in argv and "--clearenv" in argv and "--share-net" not in argv
    # What is mounted, not what is mentioned: an empty /tmp is fine even where home is /tmp.
    mounted = [argv[i + 1] for i, word in enumerate(argv) if word in {"--bind", "--ro-bind", "--dev-bind"}]
    assert mounted and not {str(Path.home()), "/home", "/"} & set(mounted)


HOME = Path.home() / ".faraday"


@pytest.mark.skipif(not (voice.status(home=HOME)["ready"] and voice.status(home=HOME)["speak_ready"]), reason="voice is not installed")
def test_what_is_said_is_what_is_heard():
    said = voice.speak("I finished the price page.", home=HOME)
    heard = voice.transcribe(said["audio_base64"], home=HOME)["text"].lower()
    assert "finished" in heard and "price page" in heard
