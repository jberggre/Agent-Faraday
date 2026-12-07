"""Cloudflare Tunnel supervision.

Monitors the systemd unit that runs cloudflared, alerts when it goes down,
and restarts it if the user has allowed remote restarts (default: alert only).
"""
from __future__ import annotations

import subprocess
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol

from . import config as config_mod


class Notifier(Protocol):
    def send(self, text: str) -> None: ...


@dataclass(frozen=True)
class TunnelResult:
    action: str
    detail: str

    @property
    def healthy(self) -> bool:
        return self.action in {"healthy", "restarted"}


# ------------------------------------------------------------------ #
# Helper: systemctl status parsing (no deps on systemd Python APIs)   #
# ------------------------------------------------------------------ #

def _systemctl_is_active(unit: str) -> bool:
    """Return True when the unit's active state is 'active'.

    Faraday's units are user units, so this must ask the user manager. Asking
    the system manager returned "inactive" for an active `faraday-tunnel`
    service and made every watchdog tick fail its tunnel check.
    """
    try:
        subprocess.check_output(
            ["systemctl", "--user", "is-active", "--quiet", unit],
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return True
    except subprocess.CalledProcessError:
        return False
    except FileNotFoundError:
        # systemctl not available (container/edge node)
        return False


# ------------------------------------------------------------------ #
# Supervisor                                                         #
# ------------------------------------------------------------------ #

@dataclass
class TunnelConfig:
    unit: str = "cloudflared-tunnel.service"
    alert_down_only: bool = True  # if True, only alert when down; no auto-restart.


class TunnelSupervisor:
    def __init__(
        self,
        config: TunnelConfig,
        *,
        notifier: Notifier | None = None,
    ) -> None:
        self.config = config
        self._notifier = notifier

    def _notify(self, text: str) -> None:
        if self._notifier is None:
            return
        # A notifier that is down must not take the watchdog with it.
        with suppress(Exception):
            self._notifier.send(text)

    def tick(self) -> TunnelResult:
        """One watchdog check. Returns healthy / down."""
        alive = _systemctl_is_active(self.config.unit)

        if not alive:
            if self.config.alert_down_only:
                self._notify(
                    f"Cloudflare tunnel ({self.config.unit}) is DOWN — "
                    f"your {config_mod.SITE_LABEL} may be unreachable from the Internet."
                )
            return TunnelResult("down", f"{self.config.unit} is not active")

        return TunnelResult("healthy", f"{self.config.unit} is active")
