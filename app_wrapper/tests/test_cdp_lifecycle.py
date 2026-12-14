"""Unit tests for on-demand Chrome CDP auto-launch, ref-counted shutdown, and loopback enforcement."""
from __future__ import annotations

import asyncio
import signal
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app_wrapper.drivers import cdp_session
from app_wrapper.drivers.cdp_session import CDPSessionManager


class _FakeProc:
    def __init__(self, pid: int = 42424) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.signals: list[int] = []

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return 0 if self.returncode is None else self.returncode


@pytest.mark.asyncio
async def test_auto_launch_and_auto_close_managed_chrome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alive_state = {"alive": False}
    spawned: list[tuple[list[str], _FakeProc]] = []
    fake_bin = tmp_path / "google-chrome"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    def fake_popen(cmd: list[str], **_kw: Any) -> _FakeProc:
        proc = _FakeProc(pid=51001)
        spawned.append((cmd, proc))
        alive_state["alive"] = True
        return proc

    def fake_killpg(pid: int, sig: int) -> None:
        for _cmd, proc in spawned:
            if proc.pid == pid:
                proc.signals.append(sig)
                if sig == signal.SIGTERM:
                    proc.returncode = 0
                    alive_state["alive"] = False

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(cdp_session.os, "killpg", fake_killpg)

    mgr = CDPSessionManager(
        "http://127.0.0.1:9222",
        auto_launch=True,
        headless=True,
        close_when_done=True,
        chrome_binary=str(fake_bin),
        profile_dir=tmp_path / "profile",
    )
    monkeypatch.setattr(mgr, "is_chrome_alive", lambda: _async_val(alive_state["alive"]))

    async with mgr.use_session() as alive:
        assert alive is True
        assert len(spawned) == 1
        cmd, proc = spawned[0]
        assert "--headless=new" in cmd
        assert "--remote-debugging-address=127.0.0.1" in cmd
        assert "--remote-debugging-port=9222" in cmd
        assert "--no-restore-session-state" in cmd
        assert proc.signals == []

    # After exiting use_session(), managed Chrome was cleanly terminated
    assert spawned[0][1].signals == [signal.SIGTERM]
    assert mgr._managed_proc is None
    assert alive_state["alive"] is False


@pytest.mark.asyncio
async def test_concurrent_sessions_share_one_chrome_until_both_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alive_state = {"alive": False}
    spawned: list[_FakeProc] = []
    fake_bin = tmp_path / "google-chrome"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    def fake_popen(_cmd: list[str], **_kw: Any) -> _FakeProc:
        proc = _FakeProc(pid=52002)
        spawned.append(proc)
        alive_state["alive"] = True
        return proc

    def fake_killpg(pid: int, sig: int) -> None:
        for proc in spawned:
            if proc.pid == pid:
                proc.signals.append(sig)
                proc.returncode = 0
                alive_state["alive"] = False

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(cdp_session.os, "killpg", fake_killpg)

    mgr = CDPSessionManager(
        "http://127.0.0.1:9222",
        chrome_binary=str(fake_bin),
        profile_dir=tmp_path / "profile",
    )
    monkeypatch.setattr(mgr, "is_chrome_alive", lambda: _async_val(alive_state["alive"]))

    events: list[str] = []

    async def worker(name: str, hold_s: float) -> None:
        async with mgr.use_session() as alive:
            assert alive is True
            events.append(f"enter:{name}:sigs={len(spawned[0].signals)}")
            await asyncio.sleep(hold_s)
            events.append(f"exit:{name}:sigs={len(spawned[0].signals)}")

    await asyncio.gather(worker("gemini", 0.04), worker("copilot", 0.08))
    assert len(spawned) == 1
    assert spawned[0].signals == [signal.SIGTERM]
    # Chrome stayed running while the first worker exited and the second was still active
    assert "exit:gemini:sigs=0" in events
    assert "exit:copilot:sigs=0" in events


@pytest.mark.asyncio
async def test_external_chrome_is_never_spawned_or_terminated(monkeypatch: pytest.MonkeyPatch) -> None:
    popen_calls: list[Any] = []
    kill_calls: list[Any] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: popen_calls.append(a))
    monkeypatch.setattr(cdp_session.os, "killpg", lambda pid, sig: kill_calls.append((pid, sig)))

    mgr = CDPSessionManager("http://127.0.0.1:9222")
    monkeypatch.setattr(mgr, "is_chrome_alive", lambda: _async_val(True))

    async with mgr.use_session() as alive:
        assert alive is True
        assert mgr._managed_proc is None

    assert popen_calls == []
    assert kill_calls == []


def test_non_loopback_cdp_url_is_rejected() -> None:
    with pytest.raises(ValueError, match="loopback"):
        CDPSessionManager("http://0.0.0.0:9222")
    with pytest.raises(ValueError, match="loopback"):
        CDPSessionManager("http://203.0.113.10:9222")


async def _async_val(val: bool) -> bool:
    return val
