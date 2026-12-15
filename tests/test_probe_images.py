"""`faraday probe --images` asks the helpers for a picture and reports counts and sizes."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("app_wrapper.router", reason="app_wrapper extra is optional")

from faraday_ops import probe_images


def test_a_picture_is_counted_and_an_empty_answer_is_not(tmp_path: Path) -> None:
    """The report says what came back: a drawn PNG has bytes, a refused helper has its code."""
    png = tmp_path / "one.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(2048))
    drawn = probe_images.measure(
        {"artifacts": [str(png), str(tmp_path / "gone.png")], "elapsed_ms": 12}
    )
    assert drawn["ok"] is True
    assert drawn["png_count"] == 1
    assert drawn["png_bytes"] == png.stat().st_size
    refused = probe_images.measure({"artifacts": [], "error_code": "AUTH_REQUIRED"})
    assert refused["ok"] is False
    assert refused["png_count"] == 0
    assert refused["error_code"] == "AUTH_REQUIRED"


def test_each_helper_is_asked_once_and_the_table_names_it(monkeypatch) -> None:
    """One request per helper: a helper that cannot answer must not stop the next one."""
    asked: list[tuple[str, str]] = []

    async def fake(prompt: str, preferred_app: str = "auto", session_mode: str = "ephemeral") -> dict:
        asked.append((prompt, preferred_app))
        if preferred_app == "gemini_web":
            return {"artifacts": [], "error_code": "AUTH_REQUIRED", "error_message": "sign in"}
        return {"artifacts": [], "error_code": "NONE"}

    monkeypatch.setattr("app_wrapper.mcp_server.ask_wrapped_app", fake)
    report = probe_images.run(["gemini_web", "copilot_web"])
    assert [app for _prompt, app in asked] == ["gemini_web", "copilot_web"]
    assert all(prompt.startswith("/img ") for prompt, _app in asked)
    assert report["ok"] is False
    table = probe_images.markdown(report)
    assert "`gemini_web`" in table and "AUTH_REQUIRED" in table
