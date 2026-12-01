"""The voice routes, and bodies big enough for a picture or a recording."""
from __future__ import annotations

import json
from pathlib import Path

from faraday_ops import voice
from tests.test_workbench_runtime_http import request, start


def refused(*args) -> bool:
    """An oversized body is answered 413, or the connection is closed while it is still being sent."""
    try:
        return request(*args)[0] == 413
    except (BrokenPipeError, ConnectionResetError):
        return True


def test_status_transcribe_and_auth(tmp_path: Path, monkeypatch) -> None:
    server, sock, token, thread, _ws, _rt = start(tmp_path, [])
    try:
        assert request(sock, "/v1/voice/status", "wrong")[0] in (401, 403)
        code, raw = request(sock, "/v1/voice/status", token)
        assert code == 200 and json.loads(raw)["ready"] is False
        code, raw = request(sock, "/v1/voice/transcribe", token, "POST", {"audio_base64": "aGk="})
        assert code == 503 and "not installed" in raw
        monkeypatch.setattr(voice, "transcribe", lambda data: {"ok": True, "text": f"{len(data)}", "seconds": 1})
        assert json.loads(request(sock, "/v1/voice/status", token)[1])["google_ready"] is False
        code, raw = request(sock, "/v1/voice/speak", token, "POST", {"text": "hi", "engine": "google"})
        assert code == 400 and "off" in raw
        big = "a" * 2_000_000
        assert request(sock, "/v1/voice/transcribe", token, "POST", {"audio_base64": big})[0] == 200
        assert refused(sock, "/v1/workbench/preferences", token, "POST", {"x": big})
        code, raw = request(sock, "/v1/workbench/projects/attach", token, "POST", {"project": "/nope", "name": "a.png", "data_base64": big})
        assert code == 400, raw
        assert refused(sock, "/v1/voice/transcribe", token, "POST", {"audio_base64": "a" * 12_000_000})
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
