"""The usage monitor starts with Faraday's control service and stops with it."""
from __future__ import annotations

from faraday_ops.control import server as server_mod
from faraday_ops.usage_monitor import monitor


def test_the_control_service_starts_and_stops_the_usage_monitor(monkeypatch, tmp_path):
    seen: list[str] = []

    class FakeMonitor:
        def __init__(self, cfg):
            seen.append("made")

        def start(self):
            seen.append("started")

        def stop(self):
            seen.append("stopped")

    monkeypatch.setattr(monitor, "Monitor", FakeMonitor)
    quiet = server_mod.make_server({}, socket_path=tmp_path / "a.sock", token_path=tmp_path / "token")
    quiet.server_close()
    assert seen == []  # a server built for a test or a one-off call starts nothing
    served = server_mod.make_server(
        {}, socket_path=tmp_path / "b.sock", token_path=tmp_path / "token", start_publisher=True
    )
    assert seen == ["made", "started"]
    served.server_close()
    assert seen == ["made", "started", "stopped"]
