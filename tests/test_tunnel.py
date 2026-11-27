"""The site ingress probe must ask the manager that owns Faraday's units."""

from __future__ import annotations

from faraday_ops import tunnel


def test_the_tunnel_probe_uses_the_user_manager(monkeypatch):
    seen: dict = {}

    def fake(argv, **kwargs):
        seen["argv"] = list(argv)
        return b"active\n"

    monkeypatch.setattr(tunnel.subprocess, "check_output", fake)
    assert tunnel._systemctl_is_active("faraday-tunnel.service") is True
    assert seen["argv"][:3] == ["systemctl", "--user", "is-active"]
    assert seen["argv"][-1] == "faraday-tunnel.service"


def test_a_down_tunnel_names_the_unit(monkeypatch):
    def fake(argv, **kwargs):
        raise tunnel.subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(tunnel.subprocess, "check_output", fake)
    result = tunnel.TunnelSupervisor(tunnel.TunnelConfig(unit="faraday-tunnel.service")).tick()
    assert result.healthy is False
    assert result.action == "down"
    assert "faraday-tunnel.service" in result.detail
