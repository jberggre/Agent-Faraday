"""RemoteManager: high-level lifecycle for the Remote Control gateway."""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Any, Callable

from .crypto import require_cryptography
from .gateway import RemoteBridge, RemoteGateway
from .net import detect_tailscale_info, validate_bind_address
from .store import PairingError, RemoteDeviceStore


class RemoteError(RuntimeError):
    """Raised when a remote-control operation fails."""


def _resolve_data_dir(data_dir: Path | str | None, cfg: dict[str, Any] | None) -> Path:
    if data_dir is not None:
        return Path(data_dir)
    from .. import config as config_mod

    return config_mod.data_dir(cfg or {})


class RemoteManager:
    """High-level controller for the phone-pairing gateway."""

    def __init__(
        self,
        *,
        data_dir: Path | str | None = None,
        cfg: dict[str, Any] | None = None,
        bridge: RemoteBridge | None = None,
        tailscale_detector: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._data_dir = _resolve_data_dir(data_dir, cfg)
        self.store = RemoteDeviceStore(self._data_dir / "remote_devices.json")
        self.bridge = bridge or RemoteBridge()
        self._gateway: RemoteGateway | None = None
        self._lock = threading.Lock()
        self._cfg = cfg or {}
        self._tailscale_detector = tailscale_detector or detect_tailscale_info

    # -- helpers -----------------------------------------------------------

    def _detect_tailscale(self) -> dict[str, Any]:
        return self._tailscale_detector()

    def _pending_attempt_or_None(self) -> dict[str, Any] | None:
        pp = self.store.pending_pairing_summary()
        if pp is None:
            return None
        attempt = pp.get("attempt")
        if not isinstance(attempt, dict):
            return None
        return {
            "attempt_id": attempt["attempt_id"],
            "device_name": attempt["device_name"],
            "confirm_digits": attempt["confirm_digits"],
            "expires_at": attempt["expires_at"],
            "passkey_attestation_fmt": attempt.get("passkey_attestation_fmt", "none"),
        }

    def _public_url(self) -> str:
        gw = self._gateway
        if not gw or not gw.running:
            return ""
        info = self._detect_tailscale()
        if info.get("magicdns") and info.get("ip") and gw.host == info["ip"]:
            bound_port = gw._bound_port or int((self._cfg.get("remote") or {}).get("port", 8790))
            return f"{gw.scheme}://{info['magicdns']}:{bound_port}"
        return gw.url

    # -- public API --------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "running": bool(self._gateway and self._gateway.running),
            "url": self._public_url(),
            "tailscale": self._detect_tailscale(),
            "devices": [d for d in self.store.list_devices() if not d.get("revoked")],
            "pending_attempt": self._pending_attempt_or_None(),
        }

    def open_gateway(
        self,
        *,
        host: str = "",
        port: int | None = None,
        allow_loopback: bool = False,
        tls_cert: Path | str | None = None,
        tls_key: Path | str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._gateway is not None and self._gateway.running:
                return self.status()

            try:
                require_cryptography()
            except RuntimeError as exc:
                raise RemoteError(str(exc)) from None

            target_host = host.strip()
            info = self._detect_tailscale()
            allowed_hosts: list[str] = []

            if not allow_loopback:
                if not info.get("available") or not info.get("ip"):
                    raise RemoteError(
                        "Tailscale is not available; Remote Control only binds to a Tailscale address."
                    )
                if not target_host:
                    target_host = str(info["ip"])
                elif target_host != str(info["ip"]):
                    raise RemoteError(
                        "Bind address must match the host's detected Tailscale address."
                    )
                if info.get("magicdns"):
                    allowed_hosts.append(str(info["magicdns"]))
            elif not target_host:
                target_host = "127.0.0.1"

            try:
                validated = validate_bind_address(target_host, allow_loopback=allow_loopback)
            except ValueError as exc:
                raise RemoteError(str(exc)) from None

            remote_cfg = (self._cfg.get("remote") or {}) if isinstance(self._cfg, dict) else {}
            target_port = int(port) if port is not None else int(remote_cfg.get("port", 8790))

            cert_path = Path(tls_cert) if tls_cert else (Path(remote_cfg["tls_cert"]) if remote_cfg.get("tls_cert") else None)
            key_path = Path(tls_key) if tls_key else (Path(remote_cfg["tls_key"]) if remote_cfg.get("tls_key") else None)
            if not allow_loopback and (cert_path is None or key_path is None) and info.get("magicdns"):
                tls_dir = self._data_dir / "tls"
                cand_cert = tls_dir / f"{info['magicdns']}.crt"
                cand_key = tls_dir / f"{info['magicdns']}.key"
                if cand_cert.is_file() and cand_key.is_file():
                    cert_path, key_path = cand_cert, cand_key

            try:
                gw = RemoteGateway(
                    self.store,
                    self.bridge,
                    host=validated,
                    port=target_port,
                    allow_loopback=allow_loopback,
                    tls_cert=cert_path,
                    tls_key=key_path,
                    allowed_hosts=allowed_hosts,
                    cfg=self._cfg,
                )
            except (ValueError, RuntimeError) as exc:
                raise RemoteError(str(exc)) from None
            gw.start()
            self._gateway = gw

        # Register proactive-ping push hook and bridge event publisher
        with contextlib.suppress(Exception):
            from .. import proactive_pings as _pp

            _pp.register_push_hook(self.push_proactive_ping)
        with contextlib.suppress(Exception):
            set_ep = getattr(self.bridge, "set_event_publisher", None)
            if callable(set_ep):
                set_ep(getattr(self._gateway, "publish_event", None))

        return self.status()

    def _detach_hooks(self) -> None:
        with contextlib.suppress(Exception):
            from .. import proactive_pings as _pp

            _pp.unregister_push_hook(self.push_proactive_ping)
        with contextlib.suppress(Exception):
            set_ep = getattr(self.bridge, "set_event_publisher", None)
            if callable(set_ep):
                set_ep(None)

    def close_gateway(self) -> dict[str, Any]:
        with self._lock:
            if self._gateway is not None and self._gateway.running:
                self._gateway.close()
            self._gateway = None
        self._detach_hooks()
        return self.status()

    def create_pairing_qr(self) -> dict[str, Any]:
        if not self._gateway or not self._gateway.running:
            raise RemoteError(
                'Press "Open for phones" first before generating a pairing QR.'
            )

        host_url = self._public_url()
        pairing = self.store.create_pairing(host_url=host_url)
        return {"ok": True, **pairing}

    def confirm_pairing(self, attempt_id: str, digits: str) -> dict[str, Any]:
        try:
            res = self.store.confirm_pairing(attempt_id, digits)
        except PairingError as exc:
            raise RemoteError(str(exc)) from None
        return {
            "ok": True,
            "device_id": res["device_id"],
            "device_name": res["device_name"],
            "status": self.status(),
        }

    def revoke_device(self, device_id: str) -> dict[str, Any]:
        with self._lock:
            if self._gateway and self._gateway.running:
                self._gateway.revoke_device(device_id)
            else:
                self.store.revoke_device(device_id)

            # If no non-revoked devices remain, auto-close
            remaining = [d for d in self.store.list_devices() if not d.get("revoked")]
            if not remaining and self._gateway is not None:
                self._gateway.close()
                self._gateway = None
                self._detach_hooks()

        return {"ok": True, "revoked": device_id, **self.status()}

    def revoke_all(self) -> dict[str, Any]:
        with self._lock:
            count = 0
            if self._gateway and self._gateway.running:
                count = self._gateway.revoke_all()
            else:
                count = self.store.revoke_all()
            # Always close gateway after revoking all
            if self._gateway is not None:
                self._gateway.close()
                self._gateway = None
        self._detach_hooks()

        return {"ok": True, "revoked_count": count, **self.status()}

    def push_proactive_ping(self, payload: dict[str, Any]) -> int:
        if self._gateway and self._gateway.running:
            return self._gateway.push_proactive_ping(payload)
        return 0
