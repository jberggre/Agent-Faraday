"""RC3: Host-side RemoteManager lifecycle, Tailscale-only TLS enforcement, and last-device auto-close."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.remote.crypto import generate_p256_keypair
import secrets
from faraday_ops.remote.manager import RemoteError, RemoteManager


def test_remote_manager_is_off_by_default_and_refuses_qr_until_opened(tmp_path: Path):
    mgr = RemoteManager(
        data_dir=tmp_path,
        cfg={"remote": {"enabled": False, "port": 0}},
        tailscale_detector=lambda: {"available": True, "ip": "100.80.1.2", "magicdns": "host.tail.ts.net"},
    )
    st = mgr.status()
    assert st["running"] is False
    assert st["tailscale"]["available"] is True
    assert st["devices"] == []

    with pytest.raises(RemoteError, match="Open"):
        mgr.create_pairing_qr()


def test_remote_manager_open_pair_confirm_and_auto_close_on_last_device_revoke(tmp_path: Path):
    mgr = RemoteManager(
        data_dir=tmp_path,
        cfg={"remote": {"enabled": True, "port": 0}},
        tailscale_detector=lambda: {"available": True, "ip": "100.80.1.2", "magicdns": "host.tail.ts.net"},
    )
    _priv, pub_b64 = generate_p256_keypair()
    try:
        st = mgr.open_gateway(host="127.0.0.1", port=0, allow_loopback=True)
        assert st["running"] is True
        assert st["url"].startswith("http://127.0.0.1:")

        qr = mgr.create_pairing_qr()
        assert "#t=" in qr["qr_url"]
        assert "<svg" in qr["qr_svg"]

        pk_priv, pk_pub = generate_p256_keypair()
        att = mgr.store.begin_phone_pairing(
            pairing_token=qr["pairing_token"],
            device_name="pixel-owner",
            public_key=pub_b64,
            passkey_credential_id=secrets.token_hex(16),
            passkey_public_key=pk_pub,
            client_ip="100.80.1.9",
        )
        assert mgr.status()["pending_attempt"]["attempt_id"] == att["attempt_id"]

        confirmed = mgr.confirm_pairing(att["attempt_id"], att["confirm_digits"])
        assert confirmed["ok"] is True
        did = confirmed["device_id"]
        assert len(mgr.status()["devices"]) == 1

        rev = mgr.revoke_device(did)
        assert rev["ok"] is True
        assert rev["running"] is False
    finally:
        mgr.close_gateway()


def test_remote_manager_refuses_tailscale_without_tls_or_without_tailscale(tmp_path: Path):
    mgr_no_ts = RemoteManager(
        data_dir=tmp_path,
        cfg={"remote": {"enabled": True, "port": 0}},
        tailscale_detector=lambda: {"available": False, "ip": "", "magicdns": ""},
    )
    with pytest.raises(RemoteError, match="Tailscale"):
        mgr_no_ts.open_gateway(allow_loopback=False)

    # Tailscale available, but no TLS cert/key -> plain HTTP refused!
    mgr_no_tls = RemoteManager(
        data_dir=tmp_path,
        cfg={"remote": {"enabled": True, "port": 0}},
        tailscale_detector=lambda: {"available": True, "ip": "100.80.1.2", "magicdns": "host.tail.ts.net"},
    )
    with pytest.raises(RemoteError, match="TLS"):
        mgr_no_tls.open_gateway(allow_loopback=False)

    # Mismatched CGNAT IP that isn't the detected Tailscale IP -> refused!
    with pytest.raises(RemoteError, match="Tailscale"):
        mgr_no_tls.open_gateway(host="100.80.9.9", allow_loopback=False)


def test_remote_static_pwa_assets_exist_and_avoid_inline_scripts():
    remote_dir = Path("web/workbench/remote")
    for name in ("pair.html", "manifest.webmanifest", "sw.js", "remote.js", "remote.css"):
        f = remote_dir / name
        assert f.is_file(), f"missing {f}"
    html = (remote_dir / "pair.html").read_text(encoding="utf-8")
    assert "<script>" not in html.lower()
    assert "onclick=" not in html.lower()
    assert 'src="/remote.js"' in html
    assert 'href="/manifest.webmanifest"' in html
    js = (remote_dir / "remote.js").read_text(encoding="utf-8")
    assert "beforeinstallprompt" in js
    assert "replaceState" in js
    assert "X-Device-Signature" in js
    assert "Add to Home Screen" in html or "Add to Home Screen" in js
