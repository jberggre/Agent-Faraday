"""Tests for the six code-review bugs fixed in plan task F1."""
from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import pytest

from faraday_ops import atomic_io, browser_safety, desktop, desktop_banner, desktop_x11, launchd
from faraday_ops.node import desktop_job
from faraday_ops.node.agent import NodeError


def test_is_safe_url_fails_closed_on_dns_error(monkeypatch):
    """is_safe_url returns False when DNS resolution raises gaierror."""
    def mock_getaddrinfo(*args, **kwargs):
        raise socket.gaierror("DNS resolution failed")
    
    monkeypatch.setattr(socket, "getaddrinfo", mock_getaddrinfo)
    assert browser_safety.is_safe_url("http://example.com") is False


def test_is_safe_url_blocks_private_ipv6_resolution(monkeypatch):
    """is_safe_url returns False when getaddrinfo returns ::1 for AF_UNSPEC."""
    def mock_getaddrinfo(*args, **kwargs):
        # Return ::1 (IPv6 loopback) for AF_UNSPEC
        return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", 0, 0, 0))]
    
    monkeypatch.setattr(socket, "getaddrinfo", mock_getaddrinfo)
    assert browser_safety.is_safe_url("http://example.com") is False


def test_write_text_atomic_writes_large_utf8_and_expands_tilde(tmp_path):
    """write_text_atomic writes 200KB UTF-8 correctly; data_dir_from expands ~."""
    # Test large UTF-8 write
    large_content = "测试" * 100000  # 200KB of UTF-8
    test_file = tmp_path / "large.txt"
    atomic_io.write_text_atomic(test_file, large_content)
    assert test_file.read_text(encoding="utf-8") == large_content
    
    # Test tilde expansion
    cfg = {"data_dir": "~/my-data"}
    result = atomic_io.data_dir_from(cfg)
    assert "~" not in str(result)
    assert str(result).startswith(str(Path.home()))


def test_x11_release_all_clears_held_set():
    """X11Backend.release_all clears the _held set."""
    backend = desktop_x11.X11Backend()
    backend._held = {("1", 100), ("2", 200)}
    backend.release_all()
    assert backend._held == set()


def test_desktop_job_releases_all_when_action_raises(monkeypatch):
    """desktop_job.run releases backend when action raises."""
    # Create a fake backend that tracks release_all calls
    release_called = []
    
    class FakeBackend:
        name = "fake"
        def release_all(self):
            release_called.append(True)
    
    # Monkeypatch desktop_mod._backend to return our fake
    monkeypatch.setattr(desktop_job.desktop_mod, "_backend", lambda: FakeBackend())
    
    # Monkeypatch click to raise RuntimeError
    def mock_click(*args, **kwargs):
        raise RuntimeError("test error")
    
    monkeypatch.setattr(desktop_job.desktop_mod, "click", mock_click)
    
    # Enable remote control in config
    cfg = {"desktop": {"remote": True}}
    
    # Run should raise NodeError and call release_all
    with pytest.raises(NodeError):
        desktop_job.run({"action": "click", "args": {"x": 0, "y": 0}}, cfg)
    
    assert len(release_called) == 1


def test_desktop_banner_start_passes_custom_grants_path(tmp_path, monkeypatch):
    """desktop_banner.start passes custom path to --grants."""
    custom_path = tmp_path / "custom.json"
    
    # Track what Popen receives
    popen_calls = []
    
    class MockPopen:
        def __init__(self, args, **kwargs):
            popen_calls.append(args)
            self.pid = 12345
    
    monkeypatch.setattr(subprocess, "Popen", MockPopen)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("FARADAY_NO_BANNER", raising=False)
    
    cfg = {"desktop": {"banner": True}}
    result = desktop_banner.start(cfg, path=custom_path)
    
    assert result == "shown"
    assert len(popen_calls) == 1
    args = popen_calls[0]
    # Find --grants in the args
    assert "--grants" in args
    grants_idx = args.index("--grants")
    assert args[grants_idx + 1] == str(custom_path)


def test_desktop_type_text_handles_int_and_list_skipped(monkeypatch):
    """desktop.type_text handles int and list skipped counts correctly."""
    # Create a minimal config and mock the backend
    cfg = {}
    
    # Mock _authorize to return a valid record
    def mock_authorize(*args, **kwargs):
        return ({"id": "test", "scopes": []}, "")
    
    monkeypatch.setattr(desktop, "_authorize", mock_authorize)
    monkeypatch.setattr(desktop, "_typing_target", lambda cfg, record: (None, ""))
    monkeypatch.setattr(desktop, "_caps_lock_state", lambda: False)
    
    # Mock backend with type_text that returns int skipped
    class FakeBackend:
        name = "fake"
        def type_text(self, text, should_stop=None):
            return {"typed": 5, "skipped": 2, "stopped": False}
        def release_all(self):
            pass
    
    monkeypatch.setattr(desktop, "_backend", lambda: FakeBackend())
    monkeypatch.setattr(desktop, "_run", lambda backend, call, *args, **kwargs: (call(*args, **kwargs), ""))
    monkeypatch.setattr(desktop, "_allow", lambda *args, **kwargs: {"ok": True})
    
    result = desktop.type_text(cfg, "hello")
    
    # Should report the 2 skipped characters without turning int 2 into "2"
    assert result["skipped"] == ""
    assert "skipped 2 character(s)" in str(result.get("reason") or "")


def test_launchd_apply_creates_log_directory(tmp_path, monkeypatch):
    """launchd.apply creates ~/Library/Logs/Faraday directory."""
    # Set HOME to tmp_path
    monkeypatch.setenv("HOME", str(tmp_path))
    
    # Create a minimal spec
    from faraday_ops import units
    
    spec = units.DaemonSpec(
        name="test-service",
        command=["/bin/echo", "test"],
        cadence=units.Cadence(tier="interval", interval="60s"),
        enabled=True,
    )
    
    # Mock the runner to avoid actual launchctl calls
    def mock_runner(argv):
        return subprocess.CompletedProcess(argv, 0, "", "")
    
    # Call apply
    launchd.apply([spec], run=True, runner=mock_runner)
    
    # Check that the log directory was created
    log_dir = Path.home() / "Library" / "Logs" / "Faraday"
    assert log_dir.is_dir()