"""The backend seam: one policy layer, whatever platform is underneath.

A fake backend stands in for macOS and Windows, so these run on Linux. They prove
that the grant, lock and password guards sit above the backend, and that an
action which fails part-way never leaves a button held.
"""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from typing import Any

import pytest

from faraday_ops import config, desktop, desktop_backend

MOMENT = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


class FakeBackend:
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.locked: bool | None = False
        self.secure: bool | None = False
        self.title = "Notes"
        self.fail_drag = False

    def idle_ms(self) -> tuple[int | None, str]:
        return 0, ""

    def lock_state(self) -> bool | None:
        return self.locked

    def windows(self, limit: int) -> list[Any]:
        return []

    def focused(self) -> Any:
        return {
            "id": 5, "title": self.title, "app": "Notes", "pid": 1,
            "x": 0, "y": 0, "w": 10, "h": 10, "focused": True,
        }

    def above(self, window_id: int) -> list[tuple[int, int, int, int]] | None:
        return []

    def capture(self, path, region) -> None:
        self.calls.append("capture")

    def type_text(self, text: str, should_stop=None) -> None:
        self.calls.append("type_text")

    def key(self, combo: str) -> None:
        self.calls.append("key")

    def move(self, x: int, y: int) -> None:
        self.calls.append("move")

    def click(self, x: int, y: int, button: str, count: int) -> None:
        self.calls.append("click")

    def scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        self.calls.append("scroll")

    def drag(self, x1, y1, x2, y2, button, steps: int = 12) -> None:
        self.calls.append("drag")
        if self.fail_drag:
            raise OSError("the connection dropped mid-drag")

    def focus(self, window_id: int) -> None:
        self.calls.append("focus")

    def secure_input(self) -> bool | None:
        return self.secure

    def permissions(self) -> dict[str, bool | None]:
        return {}

    def release_all(self) -> None:
        self.calls.append("release_all")


@pytest.fixture
def fake(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(desktop_backend, "current", lambda: backend)
    monkeypatch.setattr(sys, "platform", "darwin")
    return backend


@pytest.fixture
def cfg(tmp_path, monkeypatch, fake):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    loaded = config.load()
    loaded["desktop"]["enabled"] = True
    return loaded


def _granted(cfg) -> None:
    outcome = desktop.grant(cfg, 10, "test: backend seam", actor="test", now=MOMENT)
    assert outcome["ok"], outcome


def test_type_text_refused_when_secure_input_is_on(cfg, fake):
    _granted(cfg)
    fake.secure = True
    result = desktop.type_text(cfg, "hi", now=MOMENT)
    assert result["ok"] is False
    assert "password" in result["reason"]
    assert "type_text" not in fake.calls


def test_type_text_refused_when_the_secure_input_check_fails(cfg, fake, monkeypatch):
    _granted(cfg)

    def broken() -> bool:
        raise OSError("Carbon is unavailable")

    monkeypatch.setattr(fake, "secure_input", broken)
    result = desktop.type_text(cfg, "hi", now=MOMENT)
    assert result["ok"] is False
    assert "password" in result["reason"]
    assert "type_text" not in fake.calls


def test_secure_input_is_checked_before_the_title(cfg, fake):
    _granted(cfg)
    fake.secure = True
    fake.title = "Sign in"
    result = desktop.key(cfg, "ctrl+l", now=MOMENT)
    assert result["ok"] is False
    assert "password" in result["reason"]
    assert "key" not in fake.calls


def test_type_text_refused_when_locked(cfg, fake):
    _granted(cfg)
    fake.locked = True
    result = desktop.type_text(cfg, "hi", now=MOMENT)
    assert result["ok"] is False
    assert "lock" in result["reason"]
    assert "type_text" not in fake.calls


def test_primary_maps_per_platform():
    assert desktop_backend.normalize_combo("primary+c", "darwin") == ["cmd", "c"]
    assert desktop_backend.normalize_combo("primary+c", "linux") == ["ctrl", "c"]
    assert desktop_backend.normalize_combo("win+Super+cmd+x", "linux") == ["cmd", "x"]


def test_unknown_key_is_refused():
    with pytest.raises(ValueError):
        desktop_backend.normalize_combo("ctrl+nosuchkey", "linux")


def test_no_grant_means_no_backend_call(cfg, fake):
    result = desktop.click(cfg, 1, 1, now=MOMENT)
    assert result["ok"] is False
    assert fake.calls == []


def test_a_failed_drag_releases_the_button(cfg, fake):
    _granted(cfg)
    fake.fail_drag = True
    result = desktop.drag(cfg, (1, 1), (50, 50), now=MOMENT)
    assert result["ok"] is False
    assert "dropped" in result["reason"]
    assert fake.calls[-1] == "release_all"


def test_an_input_action_releases_everything_afterwards(cfg, fake):
    _granted(cfg)
    assert desktop.click(cfg, 3, 4, now=MOMENT)["ok"] is True
    assert fake.calls == ["click", "release_all"]


def test_every_action_is_journalled_with_the_backend_name(cfg, fake):
    _granted(cfg)
    assert desktop.move(cfg, 5, 6, now=MOMENT)["ok"] is True
    refused = desktop.click(cfg, 1, 1, button=9, now=MOMENT)
    assert refused["ok"] is False
    lines = [
        json.loads(line)
        for line in (config.data_dir(cfg) / "autonomy.jsonl").read_text().splitlines()
    ]
    acted = [line for line in lines if line["event"] in {"desktop_action", "desktop_refused"}]
    assert len(acted) >= 2
    assert all(line["backend"] == "fake" for line in acted)


def test_current_refuses_an_unsupported_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "plan9")
    with pytest.raises(desktop.DesktopUnavailable):
        desktop_backend.current()


def test_capabilities_name_the_backend_and_permissions(cfg, fake):
    """capabilities() should include backend name and permissions dict."""
    caps = desktop.capabilities(cfg)
    assert caps["backend"] == "fake"
    assert caps["permissions"] == fake.permissions()


def test_mac_hint_says_where_to_allow_it():
    """setup_hint for darwin should mention Accessibility and System Settings paths."""
    hint = desktop_backend.setup_hint("darwin", {"accessibility": False, "screen_recording": True})
    assert hint is not None
    assert "Accessibility" in hint
    assert "System Preferences > Security & Privacy > Privacy" in hint or "System Settings > Privacy & Security" in hint


def test_mac_hint_names_the_gui_session():
    """setup_hint for darwin should mention GUI session requirement."""
    hint = desktop_backend.setup_hint("darwin", {"gui_session": False})
    assert hint is not None
    assert "logged-in user" in hint.lower() or "session" in hint.lower()


def test_windows_hint_names_elevated_windows():
    """setup_hint for win32 should mention elevated windows."""
    hint = desktop_backend.setup_hint("win32", {"interactive_desktop": True, "foreground_elevated": True})
    assert hint is not None
    assert "administrator" in hint.lower() or "elevated" in hint.lower()


def test_nothing_missing_means_no_hint():
    """setup_hint should return None when all permissions are granted."""
    hint = desktop_backend.setup_hint("darwin", {"accessibility": True, "screen_recording": True, "gui_session": True})
    assert hint is None


def test_screen_tools_wording_is_platform_neutral():
    """When capabilities raises, screen-tools refusal should not say 'X11'."""
    from faraday_ops.workbench import screen_tools

    # Create a fake desktop module that raises
    class RaisingDesktop:
        def capabilities(self, _cfg):
            raise RuntimeError("no display")

    fake_desktop = RaisingDesktop()

    available, reason = screen_tools.availability(
        {"data_dir": "/tmp"},
        private=True,
        local_provider=True,
        vision=True,
        desktop_module=fake_desktop,
    )
    assert not available
    assert "X11" not in reason
    assert "Desktop control is unavailable" in reason or "unavailable" in reason.lower()


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_the_suite_never_reaches_a_real_mac_or_windows_screen(monkeypatch, platform):
    """A test run on a Mac or a Windows machine must not click, type or capture for real."""
    monkeypatch.setattr(sys, "platform", platform)
    assert type(desktop_backend.current()).__name__ == "X11Backend"
