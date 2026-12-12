"""Tests for faraday_ops.tunnel_plan: the Cloudflare tunnel ingress planner."""
from __future__ import annotations

import types
from pathlib import Path

import pytest
import yaml

from faraday_ops import cli, sites, tunnel_plan


def _config_text() -> str:
    return (
        "tunnel: 11111111-2222-3333-4444-555555555555\n"
        "credentials-file: /x/creds.json\n"
        "ingress:\n"
        "  - hostname: shop.example.com\n"
        "    service: http://127.0.0.1:8123\n"
        "  - service: http_status:404\n"
    )


def test_plan_inserts_before_the_catch_all_and_keeps_the_rest() -> None:
    cfg = _config_text()
    new = yaml.safe_load(tunnel_plan.plan_ingress(cfg, "Test.Example.com", 8201, allowed={8201}))
    assert new["tunnel"].startswith("1111")
    assert new["credentials-file"] == "/x/creds.json"
    assert new["ingress"][-2] == {"hostname": "test.example.com", "service": "http://127.0.0.1:8201"}
    assert new["ingress"][-1] == {"service": "http_status:404"}


def test_denied_ports_are_refused_even_when_allowed() -> None:
    cfg = _config_text()
    for port in (8130, 8788):
        with pytest.raises(tunnel_plan.TunnelPlanError, match="never published"):
            tunnel_plan.plan_ingress(cfg, "a.example.com", port, allowed={port})


def test_unregistered_port_is_refused() -> None:
    cfg = _config_text()
    with pytest.raises(tunnel_plan.TunnelPlanError, match="not a registered Faraday site"):
        tunnel_plan.plan_ingress(cfg, "a.example.com", 9999, allowed={8201})


def test_existing_hostname_is_refused() -> None:
    cfg = _config_text()
    with pytest.raises(tunnel_plan.TunnelPlanError, match="already routed"):
        tunnel_plan.plan_ingress(cfg, "shop.example.com", 8201, allowed={8201})


def test_bad_hostnames_are_refused() -> None:
    cfg = _config_text()
    for host in ("localhost", "a..b.com", "-x.example.com", "x_y.example.com"):
        with pytest.raises(tunnel_plan.TunnelPlanError):
            tunnel_plan.plan_ingress(cfg, host, 8201, allowed={8201})


def test_config_without_catch_all_is_refused() -> None:
    cfg = "tunnel: x\ningress:\n  - hostname: a.example.com\n    service: http://127.0.0.1:8123\n"
    with pytest.raises(tunnel_plan.TunnelPlanError, match="no final catch-all"):
        tunnel_plan.plan_ingress(cfg, "b.example.com", 8201, allowed={8201})


def test_allowed_ports_come_from_the_site_registry(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    sites.register({"name": "Test", "slug": "test", "path": "/tmp/test", "port": 8201,
                    "url": "http://127.0.0.1:8201/", "health_url": "http://127.0.0.1:8201/api/health",
                    "dashboard_url": "http://127.0.0.1:8201/dashboard", "unit": "test.service"})
    ports = tunnel_plan.allowed_ports()
    assert 8201 in ports
    assert 8130 not in ports


def test_apply_without_a_yes_writes_nothing(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(_config_text())
    with pytest.raises(tunnel_plan.TunnelPlanError, match="needs the owner's yes"):
        tunnel_plan.apply(p, "x", approved=False)
    assert p.read_text() == _config_text()
    assert sorted(x.name for x in tmp_path.iterdir()) == ["config.yaml"]


def test_apply_keeps_a_backup_and_replaces_the_config(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    original = _config_text()
    p.write_text(original)
    seen: list[list[str]] = []

    def yes(argv, **kwargs):
        seen.append(list(argv))
        return types.SimpleNamespace(returncode=0, stdout="OK", stderr="")

    bak = tunnel_plan.apply(p, "new", approved=True, runner=yes)
    assert p.read_text() == "new"
    assert Path(bak).read_text() == original
    assert seen[0][1:3] == ["tunnel", "--config"]


def test_apply_with_failed_validation_leaves_the_config_and_no_candidate(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    original = _config_text()
    p.write_text(original)

    def no(argv, **kwargs):
        return types.SimpleNamespace(returncode=1, stdout="", stderr="bad rule")

    with pytest.raises(tunnel_plan.TunnelPlanError, match="validation failed"):
        tunnel_plan.apply(p, "y", approved=True, runner=no)
    assert p.read_text() == original
    assert sorted(x.name for x in tmp_path.iterdir()) == ["config.yaml"]


def test_route_dns_argv() -> None:
    assert tunnel_plan.route_dns_argv("id", "h.example.com") == [
        "cloudflared", "tunnel", "route", "dns", "id", "h.example.com"
    ]


def test_cli_tunnel_plan_without_yes_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    p = tmp_path / "config.yaml"
    original = _config_text()
    p.write_text(original)
    # The CLI loads the config before dispatching; point it at our file.
    monkeypatch.setattr("faraday_ops.config.DEFAULT_CONFIG", p)
    # Register a site so the port is allowed.
    from faraday_ops import sites
    sites.register({"name": "Test", "slug": "test", "path": "/tmp", "port": 8201, "url": "http://127.0.0.1:8201", "health_url": "http://127.0.0.1:8201/health", "dashboard_url": "http://127.0.0.1:8201/dash", "unit": "test.service"})
    code = cli.main(["releases", "tunnel-plan", "--config", str(p), "--hostname", "new.example.com", "--port", "8201"])
    captured = capsys.readouterr()
    assert code == 0
    assert "nothing was changed" in captured.out
    assert p.read_text() == original


def test_existing_hostname_is_refused_case_insensitively() -> None:
    cfg = _config_text().replace("shop.example.com", "Shop.Example.COM")
    with pytest.raises(tunnel_plan.TunnelPlanError, match="already routed"):
        tunnel_plan.plan_ingress(cfg, "shop.example.com", 8201, allowed={8201})


def test_apply_refuses_denied_port_even_when_approved(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    original = _config_text()
    p.write_text(original)
    bad = (
        "tunnel: 11111111-2222-3333-4444-555555555555\n"
        "ingress:\n"
        "  - hostname: bad.example.com\n"
        "    service: http://127.0.0.1:8130\n"
        "  - service: http_status:404\n"
    )
    with pytest.raises(tunnel_plan.TunnelPlanError, match="never published"):
        tunnel_plan.apply(p, bad, approved=True)
    assert p.read_text() == original
    assert sorted(x.name for x in tmp_path.iterdir()) == ["config.yaml"]


def test_apply_cleans_candidate_when_cloudflared_is_missing(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    original = _config_text()
    p.write_text(original)

    def missing(argv, **kwargs):
        raise FileNotFoundError("no cloudflared")

    with pytest.raises(tunnel_plan.TunnelPlanError, match="validation failed"):
        tunnel_plan.apply(p, "new", approved=True, runner=missing)
    assert p.read_text() == original
    assert sorted(x.name for x in tmp_path.iterdir()) == ["config.yaml"]

