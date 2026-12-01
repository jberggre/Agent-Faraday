"""The day brief over the control socket: the owner only, and a plain reason when it fails."""
from __future__ import annotations

import json
from pathlib import Path

from faraday_ops import google_read
from tests.test_workbench_runtime_http import request, start


def test_the_brief_needs_the_owner_and_says_why_it_failed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "google-home"))
    server, sock, token, thread, _ws, _rt = start(tmp_path, [])
    try:
        for path in ("/v1/google/status", "/v1/google/brief", "/v1/accounts/status", "/v1/accounts/brief"):
            assert request(sock, path, "wrong")[0] in (401, 403)
            assert request(sock, path, token, "POST", {})[0] in (404, 405)
        code, raw = request(sock, "/v1/google/status", token)
        assert code == 200 and json.loads(raw)["connected"] is False
        code, raw = request(sock, "/v1/google/brief", token)
        assert code == 200 and json.loads(raw)["ok"] is False and "connect" in raw

        assert json.loads(request(sock, "/v1/accounts/status", token)[1]) == {"connected": False, "accounts": 0}
        code, raw = request(sock, "/v1/accounts/brief", token)
        assert code == 200 and "no connected account" in raw

        def broken(*_a, **_k):
            raise google_read.GoogleError("credentials could not be read")

        monkeypatch.setattr(google_read, "brief", broken)
        code, raw = request(sock, "/v1/google/brief", token)
        assert code == 502 and "could not be read" in raw
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
