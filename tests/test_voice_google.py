"""Gemini's voices: only when the owner turned them on, and never for private work."""
from __future__ import annotations

import base64
import io
import json
import urllib.error

import pytest

from faraday_ops import voice, voice_google
from faraday_ops.workbench.store import WorkbenchStore

ON = {"voice": {"google": True}}
KEY = "AI" + "za-test"
WAV = b"RIFF" + b"\0" * 60


def reply(data=WAV, mime="audio/wav"):
    part = {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}
    return json.dumps({"candidates": [{"content": {"parts": [part]}}]}).encode()


class Opener:
    def __init__(self, body=b"", error=None):
        self.body, self.error, self.sent = body, error, []

    def __call__(self, request, timeout):
        self.sent.append(request)
        if self.error:
            raise self.error
        return io.BytesIO(self.body)


@pytest.fixture
def runs(tmp_path):
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    store.create_run("open", session_id="s1", prompt="hello", budget={"private": False})
    store.create_run("private", session_id="s2", prompt="hello", budget={"private": True})
    store.create_run("unknown", session_id="s3", prompt="hello")
    store.create_run("later", session_id="s2", prompt="hello", budget={"private": False})
    return store


def test_each_face_has_its_own_voice_and_the_key_is_not_in_the_url():
    for persona, name in voice_google.VOICES.items():
        opener = Opener(reply())
        out = voice_google.speak("Hello.", persona, key=KEY, opener=opener)
        assert base64.b64decode(out["audio_base64"]) == WAV
        assert name in opener.sent[0].data.decode()
        assert KEY not in opener.sent[0].full_url
        assert opener.sent[0].full_url.startswith("https://generativelanguage.googleapis.com/")


def test_an_unknown_face_gets_the_first_voice():
    opener = Opener(reply())
    voice_google.speak("Hi", "nobody", key=KEY, opener=opener)
    assert voice_google.VOICES["nebula"] in opener.sent[0].data.decode()


@pytest.mark.parametrize("bad", ["", None, "x" * (voice.MAX_SPEAK + 1)])
def test_bad_text_is_not_sent(bad):
    opener = Opener(reply())
    with pytest.raises(voice.VoiceError):
        voice_google.speak(bad, "nebula", key=KEY, opener=opener)
    assert opener.sent == []


@pytest.mark.parametrize(
    "body", [b"{}", b"not json", b"[]", reply(b"not audio"), reply(mime="text/html"), b"x" * (voice_google.MAX_REPLY + 5)]
)
def test_a_strange_reply_is_refused(body):
    with pytest.raises(voice.VoiceError, match="could not"):
        voice_google.speak("Hi", "nebula", key=KEY, opener=Opener(body))


@pytest.mark.parametrize(("code", "words"), [(429, "limit"), (401, "key"), (403, "key"), (500, "could not")])
def test_errors_are_plain_and_never_show_the_key(code, words):
    error = urllib.error.HTTPError("https://x/" + KEY, code, KEY, {}, io.BytesIO(KEY.encode()))
    with pytest.raises(voice.VoiceError, match=words) as caught:
        voice_google.speak("Hi", "nebula", key=KEY, opener=Opener(error=error))
    assert KEY not in str(caught.value)


def test_redirects_are_not_followed():
    handler = voice_google.NoRedirect()
    assert handler.redirect_request(None, None, 302, "", {}, "https://elsewhere") is None


def test_it_is_off_until_the_owner_turns_it_on(runs):
    assert not voice_google.ready({}, key=KEY)
    assert not voice_google.ready({"voice": None}, key=KEY)
    assert not voice_google.ready({"voice": {"google": "yes"}}, key=KEY)
    assert not voice_google.ready(ON, key="")
    assert voice_google.ready(ON, key=KEY)
    with pytest.raises(voice.VoiceError, match="off"):
        voice_google.check({}, runs, "open", "hi", key=KEY)


@pytest.mark.parametrize("run_id", ["private", "unknown", "later", "missing", "", None])
def test_private_or_unproven_work_never_leaves(runs, run_id):
    with pytest.raises(voice.VoiceError, match="this computer"):
        voice_google.check(ON, runs, run_id, "hi", key=KEY)


def test_open_work_may_be_spoken(runs):
    voice_google.check(ON, runs, "open", "hi", key=KEY)


def test_a_private_word_in_the_reply_keeps_it_here(runs):
    cfg = {**ON, "seats": {"private_keywords": ["payroll"]}}
    with pytest.raises(voice.VoiceError, match="this computer"):
        voice_google.check(cfg, runs, "open", "The payroll is done", key=KEY)
