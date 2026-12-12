"""Tests for the desktop banner: the countdown, the window, and the start gate."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from faraday_ops import config, desktop, desktop_banner

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(desktop, "lock_state", lambda _cfg: False)
    loaded = config.load()
    loaded["desktop"]["enabled"] = True
    return loaded


class FakeTk:
    """A Tk stand-in that records calls and keeps widget state."""

    def __init__(self) -> None:
        self.attributes_calls: list[tuple] = []
        self.title_calls: list[str] = []
        self.protocol_calls: list[tuple] = []
        self.after_calls: list[tuple] = []
        self.destroy_calls = 0
        self.label_text = ""
        self.button_command = None
        self._label_widget = None
        self._button_widget = None

    def Tk(self):
        return self

    def attributes(self, *args) -> None:
        self.attributes_calls.append(args)

    def title(self, text: str) -> None:
        self.title_calls.append(text)

    def protocol(self, name: str, func) -> None:
        self.protocol_calls.append((name, func))

    def after(self, ms: int, func) -> None:
        self.after_calls.append((ms, func))

    def destroy(self) -> None:
        self.destroy_calls += 1

    def Label(self, parent, text: str = "", **kwargs):
        widget = _FakeWidget(self, text)
        self._label_widget = widget
        return widget

    def Button(self, parent, text: str = "", command=None, **kwargs):
        widget = _FakeWidget(self, text)
        widget.command = command
        self.button_command = command
        self._button_widget = widget
        return widget


class _FakeWidget:
    def __init__(self, root: FakeTk, text: str) -> None:
        self.root = root
        self.text = text
        self.command = None

    def pack(self, **kwargs) -> None:
        pass

    def config(self, **kwargs) -> None:
        if "text" in kwargs:
            self.text = kwargs["text"]
            self.root.label_text = kwargs["text"]


# --------------------------------------------------------------------------
# seconds_left and format_left
# --------------------------------------------------------------------------
def test_seconds_left_counts_down(cfg):
    desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    at_plus_61 = MOMENT + timedelta(seconds=61)
    assert desktop_banner.seconds_left(cfg, now=at_plus_61) == 239
    assert desktop_banner.format_left(239) == "3:59"
    assert desktop_banner.format_left(5) == "0:05"


def test_no_grant_means_no_seconds(cfg):
    assert desktop_banner.seconds_left(cfg, now=MOMENT) is None
    desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    desktop.revoke(cfg, actor="test", now=MOMENT)
    assert desktop_banner.seconds_left(cfg, now=MOMENT) is None
    # An expired grant also gives None.
    desktop.grant(cfg, 1.0, "test", actor="test", now=MOMENT)
    later = MOMENT + timedelta(minutes=2)
    assert desktop_banner.seconds_left(cfg, now=later) is None


# --------------------------------------------------------------------------
# The banner window
# --------------------------------------------------------------------------
def test_the_banner_is_on_top_and_shows_the_time_left(cfg):
    desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    fake = FakeTk()
    banner = desktop_banner.Banner(cfg, tk_module=fake, now_fn=lambda: MOMENT)
    assert ("-topmost", True) in fake.attributes_calls
    assert banner.tick() is True
    assert "Faraday has control of this computer" in fake.label_text
    assert "3:59" in fake.label_text or "4:59" in fake.label_text or "5:00" in fake.label_text


def test_stop_revokes_the_grant_and_closes_the_window(cfg):
    desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    fake = FakeTk()
    desktop_banner.Banner(cfg, tk_module=fake, now_fn=lambda: MOMENT)
    assert fake.button_command is not None
    fake.button_command()
    assert desktop.active_grant(cfg) is None
    assert fake.destroy_calls >= 1
    # The journal's last event is desktop_revoke with actor "banner".
    import json
    lines = (config.data_dir(cfg) / "autonomy.jsonl").read_text().splitlines()
    last = json.loads(lines[-1])
    assert last["event"] == "desktop_revoke"
    assert last["actor"] == "banner"


def test_closing_the_window_revokes_too(cfg):
    desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    fake = FakeTk()
    desktop_banner.Banner(cfg, tk_module=fake, now_fn=lambda: MOMENT)
    # Find the WM_DELETE_WINDOW handler.
    handler = None
    for name, func in fake.protocol_calls:
        if name == "WM_DELETE_WINDOW":
            handler = func
            break
    assert handler is not None
    handler()
    assert desktop.active_grant(cfg) is None


def test_the_banner_closes_when_the_grant_ends(cfg):
    desktop.grant(cfg, 1.0, "test", actor="test", now=MOMENT)
    fake = FakeTk()
    # now_fn returns a time after the grant has expired.
    after_expiry = MOMENT + timedelta(minutes=2)
    banner = desktop_banner.Banner(cfg, tk_module=fake, now_fn=lambda: after_expiry)
    assert banner.tick() is False
    assert fake.destroy_calls >= 1


# --------------------------------------------------------------------------
# start() and the grant integration
# --------------------------------------------------------------------------
def test_a_grant_starts_the_banner(cfg, monkeypatch):
    calls = []
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    monkeypatch.setattr(desktop_banner, "start", lambda cfg: calls.append(cfg) or "shown")
    result = desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    assert result["ok"] is True
    assert result["banner"] == "shown"
    assert len(calls) == 1


def test_a_banner_that_cannot_start_does_not_fail_the_grant(cfg, monkeypatch):
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    def raise_oserror(cfg):
        raise OSError("no tk")
    monkeypatch.setattr(desktop_banner, "start", raise_oserror)
    result = desktop.grant(cfg, 5.0, "test", actor="test", now=MOMENT)
    assert result["ok"] is True
    assert result["banner"].startswith("not shown")


def test_a_refused_grant_starts_no_banner(cfg, monkeypatch):
    calls = []
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    monkeypatch.setattr(desktop_banner, "start", lambda cfg: calls.append(cfg) or "shown")
    result = desktop.grant(cfg, 5.0, "", actor="test", now=MOMENT)
    assert result["ok"] is False
    assert len(calls) == 0


def test_no_banner_without_a_display_on_linux(cfg, monkeypatch):
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    def fail_popen(*args, **kwargs):
        raise AssertionError("Popen should not be called")
    monkeypatch.setattr(subprocess, "Popen", fail_popen)
    assert desktop_banner.start(cfg) == "not shown: no display"


def test_the_test_suite_never_starts_a_banner(cfg, monkeypatch):
    # conftest sets FARADAY_NO_BANNER=1; start() must honour it.
    monkeypatch.setenv("FARADAY_NO_BANNER", "1")
    def fail_popen(*args, **kwargs):
        raise AssertionError("Popen should not be called")
    monkeypatch.setattr(subprocess, "Popen", fail_popen)
    assert desktop_banner.start(cfg) == "not shown: FARADAY_NO_BANNER is set"


def test_only_one_banner_runs(cfg, monkeypatch):
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    pid_file = config.data_dir(cfg) / "desktop-banner.pid"
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    def fail_popen(*args, **kwargs):
        raise AssertionError("Popen should not be called")
    monkeypatch.setattr(subprocess, "Popen", fail_popen)
    assert desktop_banner.start(cfg) == "not shown: already showing"

def test_the_banner_process_is_told_which_grants_file_to_watch(cfg, monkeypatch, tmp_path):
    """A grant made under a non-default config must still show its banner."""
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    monkeypatch.setattr(desktop_banner.sys, "platform", "darwin")
    started: list[list[str]] = []

    class FakeProc:
        pid = 4242

    def fake_popen(argv, **_kwargs):
        started.append(list(argv))
        return FakeProc()

    monkeypatch.setattr(desktop_banner.subprocess, "Popen", fake_popen)
    assert desktop_banner.start(cfg) == "shown"
    argv = started[0]
    assert argv[argv.index("--grants") + 1] == str(desktop.grants_path(cfg))


def test_main_watches_the_grants_file_it_was_given(cfg, monkeypatch, tmp_path):
    """main() reads the grant from --grants, not from whatever the default config says."""
    desktop.grant(cfg, 5, "test", now=datetime.now(UTC))
    seen: dict[str, object] = {}

    def fake_active(_cfg, *, now=None, path=None):
        seen["path"] = path
        return None

    monkeypatch.setattr(desktop_banner.desktop_mod, "active_grant", fake_active)
    assert desktop_banner.main(["--grants", str(desktop.grants_path(cfg))]) == 0
    assert seen["path"] == str(desktop.grants_path(cfg))
