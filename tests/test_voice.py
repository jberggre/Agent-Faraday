"""Speech becomes text on this computer only, in a sandbox with no network."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

from faraday_ops import paths, voice


def fake_engine(tmp_path: Path, body: str) -> dict:
    """A stand-in interpreter and model folder; `body` runs instead of the recogniser."""
    python = tmp_path / "venvs" / "voice" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!{sys.executable}\nimport sys,json,time,os\naudio=sys.argv[-1]\n{body}\n")
    python.chmod(0o755)
    model = tmp_path / "models" / "whisper-base.en"
    model.mkdir(parents=True)
    (model / "model.bin").write_bytes(b"x")
    return {"home": tmp_path, "sandbox": False}


SAY = "print(json.dumps({'text': '  build a page ', 'seconds': 1.2}))"
CLIP = base64.b64encode(b"\x1aE\xdf\xa3webm bytes").decode()


def test_status_says_what_is_missing(tmp_path):
    state = voice.status(home=tmp_path)
    assert state["ready"] is False
    assert "not installed" in state["reason"]


def test_an_installed_engine_is_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(voice.shutil, "which", lambda name: f"/usr/bin/{name}")
    kw = fake_engine(tmp_path, SAY)
    assert voice.status(home=kw["home"])["ready"] is True


def test_speech_becomes_trimmed_text(tmp_path):
    assert voice.transcribe(CLIP, **fake_engine(tmp_path, SAY)) == {"ok": True, "text": "build a page", "seconds": 1.2}


@pytest.mark.parametrize("bad", ["", "   ", "not base64!", None, 7])
def test_bad_audio_is_refused(tmp_path, bad):
    with pytest.raises(voice.VoiceError):
        voice.transcribe(bad, **fake_engine(tmp_path, SAY))


def test_a_long_recording_is_refused_before_anything_runs(tmp_path):
    kw = fake_engine(tmp_path, f"open({str(tmp_path / 'ran')!r},'w')")
    with pytest.raises(voice.VoiceError, match="too long"):
        voice.transcribe(base64.b64encode(b"x" * (voice.MAX_AUDIO_BYTES + 1)).decode(), **kw)
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("body", ["sys.exit(3)", "print('not json')", "print('[]')", "print(json.dumps({'text': 5}))"])
def test_a_broken_engine_is_a_plain_reason(tmp_path, body):
    with pytest.raises(voice.VoiceError, match="could not"):
        voice.transcribe(CLIP, **fake_engine(tmp_path, body))


def test_a_stuck_engine_is_stopped(tmp_path):
    with pytest.raises(voice.VoiceError, match="too long"):
        voice.transcribe(CLIP, timeout_s=0.5, **fake_engine(tmp_path, "time.sleep(60)"))


def test_the_recording_is_gone_afterwards(tmp_path):
    seen = tmp_path / "seen"
    voice.transcribe(CLIP, **fake_engine(tmp_path, f"open({str(seen)!r},'w').write(audio)\n{SAY}"))
    assert not Path(seen.read_text()).exists()


def test_secrets_do_not_reach_the_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_SECRET_KEY", "hush")
    kw = fake_engine(tmp_path, "print(json.dumps({'text': json.dumps(dict(os.environ)), 'seconds': 0}))")
    assert "hush" not in voice.transcribe(CLIP, **kw)["text"]


def test_text_is_bounded(tmp_path):
    kw = fake_engine(tmp_path, "print(json.dumps({'text': 'a'*50000, 'seconds': 1}))")
    assert len(voice.transcribe(CLIP, **kw)["text"]) <= voice.MAX_TEXT


def test_the_real_command_has_no_network_and_no_home(tmp_path, monkeypatch):
    monkeypatch.setattr(voice.shutil, "which", lambda name: f"/usr/bin/{name}")
    fake_engine(tmp_path, SAY)
    argv = voice.command(tmp_path / "clip", home=tmp_path, sandbox=True)
    assert argv[0].endswith("bwrap") and "--unshare-all" in argv and "--share-net" not in argv
    # What is mounted, not what is mentioned: an empty /tmp is fine even where home is /tmp.
    mounted = [argv[i + 1] for i, word in enumerate(argv) if word in {"--bind", "--ro-bind", "--dev-bind"}]
    assert mounted and not {str(Path.home()), "/home", "/"} & set(mounted)
    assert "--clearenv" in argv


def test_without_a_sandbox_it_refuses(tmp_path, monkeypatch):
    kw = fake_engine(tmp_path, SAY)
    monkeypatch.setattr(voice.shutil, "which", lambda _n: None)
    with pytest.raises(voice.VoiceError, match="sandbox"):
        voice.transcribe(CLIP, home=kw["home"])


REAL = Path("/usr/share/sounds/alsa/Front_Center.wav")
REAL_HOME = Path.home() / ".faraday"


@pytest.mark.skipif(not REAL.exists() or not voice.status(home=REAL_HOME)["ready"], reason="speech recognition is not installed")
def test_real_speech_is_heard_in_the_real_sandbox():
    heard = voice.transcribe(base64.b64encode(REAL.read_bytes()).decode(), home=REAL_HOME)
    assert "front" in heard["text"].lower() and "center" in heard["text"].lower()


def test_home_defaults_to_the_faraday_home():
    assert voice.status()["engine"].startswith(str(paths.home()))
    json.dumps(voice.status())
