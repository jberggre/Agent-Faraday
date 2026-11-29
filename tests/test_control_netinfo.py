from __future__ import annotations

import subprocess

from faraday_ops.control import netinfo


def test_parse_ss_marks_loopback_and_exposed_ports() -> None:
    text = (
        'LISTEN 0 511 127.0.0.1:8123 0.0.0.0:* users:(("node",pid=42,fd=20))\n'
        'LISTEN 0 4096 0.0.0.0:11434 0.0.0.0:* users:(("ollama",pid=7,fd=3))\n'
        'LISTEN 0 511 [::]:9119 [::]:* users:(("python",pid=9,fd=4))\n'
    )
    rows = netinfo.parse_ss(text)
    by_port = {row["port"]: row for row in rows}
    assert by_port[8123]["exposure"] == "loopback"
    assert by_port[8123]["process"] == "node"
    assert by_port[8123]["pid"] == 42
    assert by_port[11434]["exposure"] == "all"
    assert by_port[9119]["bind"] == "::"


def test_parse_ip_brief_and_resolv() -> None:
    rows = netinfo.parse_ip_brief(
        "lo UNKNOWN 127.0.0.1/8 ::1/128\n"
        "wlp0s20f3 UP 192.168.1.5/24 fe80::1/64\n"
    )
    assert rows[0]["name"] == "lo"
    assert rows[1]["state"] == "UP"
    assert rows[1]["addresses"] == ["192.168.1.5/24", "fe80::1/64"]
    dns = netinfo.parse_resolv("nameserver 1.1.1.1\nnameserver 8.8.8.8\nsearch lan\n")
    assert dns["nameservers"] == ["1.1.1.1", "8.8.8.8"]
    assert dns["search"] == ["lan"]


def test_parse_netdev_reads_rx_tx_columns() -> None:
    text = (
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
        "    lo: 1000 1 0 0 0 0 0 0 2000 2 0 0 0 0 0 0\n"
        "  eth0: 3000 3 0 0 0 0 0 0 4000 4 0 0 0 0 0 0\n"
    )
    rows = netinfo.parse_netdev(text)
    assert rows["lo"] == (1000, 2000)
    assert rows["eth0"] == (3000, 4000)


def test_tailscale_non_object_json_is_reported_not_raised(monkeypatch) -> None:
    monkeypatch.setattr(netinfo.shutil, "which", lambda _name: "/usr/bin/tailscale")
    monkeypatch.setattr(
        netinfo,
        "_run",
        lambda argv, timeout=5.0: subprocess.CompletedProcess(argv, 0, "[]", ""),
    )

    result = netinfo.tailscale()

    assert result["available"] is False
    assert "non-object" in result["detail"]


def test_process_argv_secrets_are_redacted(monkeypatch) -> None:
    """Review A15: argv goes to the owner's browser; secrets in it must not."""
    ps = "\n".join(
        [
            "101 1 00:10 python python -m faraday_ops node serve --token s3cr3t-node --hub http://h:8788",
            "102 1 00:10 python python x.py --token=inline-tok --password hunter2",
            "103 1 00:10 python python -c x curl -H 'Authorization: Bearer abc.def' https://x",
            "104 1 00:10 node node app.js OPENAI_API_KEY=sk-live-1 TELEGRAM_BOT_TOKEN=123:abc --port 3000",
        ]
    )
    monkeypatch.setattr(
        netinfo,
        "_run",
        lambda argv, timeout=5.0: subprocess.CompletedProcess(argv, 0, ps, ""),
    )

    rows = netinfo.processes()["rows"]
    joined = " ".join(row["args"] for row in rows)

    for secret in ("s3cr3t-node", "inline-tok", "hunter2", "abc.def", "sk-live-1", "123:abc"):
        assert secret not in joined
    assert "--hub http://h:8788" in joined
    assert "--port 3000" in joined
    assert "[redacted]" in joined


def test_cloudflared_ingress_picks_valid_config_and_formats_invalid_yaml(tmp_path, monkeypatch) -> None:
    tunnels = tmp_path / ".cloudflared" / "tunnels"
    good = tunnels / "good-tunnel"
    bad = tunnels / "zzz-broken"
    good.mkdir(parents=True)
    bad.mkdir(parents=True)
    (good / "config.yaml").write_text(
        "ingress:\n  - hostname: shop.example.com\n    service: http://127.0.0.1:8123\n  - service: http_status:404\n",
        encoding="utf-8",
    )
    (bad / "config.yaml").write_text("ingress: [unclosed", encoding="utf-8")
    monkeypatch.setattr(netinfo.Path, "home", lambda: tmp_path)

    res = netinfo.cloudflared_ingress()
    assert res["available"] is True
    assert res["hostnames"] == ["shop.example.com"]

    (good / "config.yaml").unlink()
    failed = netinfo.cloudflared_ingress()
    assert failed["available"] is False
    assert "\n" not in failed["detail"]
    assert "config.yaml:" in failed["detail"]
