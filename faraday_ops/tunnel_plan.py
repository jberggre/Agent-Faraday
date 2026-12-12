"""Plan a new public hostname on the Cloudflare tunnel.

Every hostname added to a Cloudflare tunnel is public. This module writes the
change to a copy, checks it with cloudflared, and refuses Faraday's own control
ports outright. It never runs `cloudflared tunnel route dns` and never restarts
the tunnel; it only prints those commands for the owner to run.
"""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import sites as sites_mod

# Ports that must never be published through the tunnel.
DENIED_PORTS = frozenset({
    8130,   # the shop's control panel
    8788,   # the node hub
    8790,   # the remote gateway
    8080,   # llama.cpp
    11434,  # ollama
})


class TunnelPlanError(RuntimeError):
    """A tunnel plan could not be made or applied."""


def allowed_ports() -> set[int]:
    """The ports of every registered site, minus the denied ones."""
    try:
        rows = sites_mod.load()
    except sites_mod.SiteError:
        return set()
    return {int(row["port"]) for row in rows if row.get("port")} - DENIED_PORTS


def _valid_hostname(host: str) -> bool:
    """A DNS name with at least one dot, labels of letters/digits/inner hyphens."""
    if not host or "." not in host:
        return False
    labels = host.split(".")
    for label in labels:
        if not label or len(label) > 63:
            return False
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", label):
            return False
    return True


def plan_ingress(config_text: str, hostname: str, port: int, *, allowed: set[int]) -> str:
    """Return the new YAML config text with the hostname inserted before the catch-all."""
    try:
        data = yaml.safe_load(config_text)
    except yaml.YAMLError as exc:
        raise TunnelPlanError(f"could not parse the tunnel config: {exc}") from exc

    if not isinstance(data, dict):
        raise TunnelPlanError("the tunnel config is not a mapping")

    ingress = data.get("ingress")
    if not isinstance(ingress, list) or not ingress:
        raise TunnelPlanError("the tunnel config has no final catch-all rule")

    last = ingress[-1]
    if not isinstance(last, dict) or "hostname" in last or "path" in last or "service" not in last:
        raise TunnelPlanError("the tunnel config has no final catch-all rule")

    hostname = hostname.lower()
    if not _valid_hostname(hostname):
        raise TunnelPlanError(f"{hostname!r} is not a valid DNS name")

    for rule in ingress:
        if isinstance(rule, dict) and str(rule.get("hostname") or "").lower() == hostname:
            raise TunnelPlanError(f"{hostname} is already routed")

    if isinstance(port, bool) or not isinstance(port, int) or port <= 0 or port > 65535:
        raise TunnelPlanError(f"port {port!r} is not a valid TCP port")

    if port in DENIED_PORTS:
        raise TunnelPlanError(f"port {port} is one of Faraday's own services and is never published")

    if port not in allowed:
        raise TunnelPlanError(f"port {port} is not a registered Faraday site")

    new_rule: dict[str, Any] = {"hostname": hostname, "service": f"http://127.0.0.1:{port}"}
    ingress.insert(-1, new_rule)
    data["ingress"] = ingress
    return yaml.safe_dump(data, sort_keys=False)


def _check_no_denied_ports_in_yaml(text: str) -> None:
    """Defense in depth: refuse any tunnel ingress rule pointing at a denied port."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return
    if not isinstance(data, dict):
        return
    ingress = data.get("ingress")
    if not isinstance(ingress, list):
        return
    for rule in ingress:
        if not isinstance(rule, dict):
            continue
        service = str(rule.get("service") or "")
        match = re.search(r":(\d+)(?:/|$)", service)
        if match and int(match.group(1)) in DENIED_PORTS:
            raise TunnelPlanError(
                f"port {match.group(1)} is one of Faraday's own services and is never published"
            )


def validate(config_path: Path, *, runner=subprocess.run, cloudflared: str = "cloudflared") -> tuple[bool, str]:
    """Run cloudflared's ingress validate; return (ok, text)."""
    argv = [cloudflared, "tunnel", "--config", str(config_path), "ingress", "validate"]
    try:
        result = runner(argv, capture_output=True, text=True)
    except OSError as exc:
        return False, str(exc)
    ok = result.returncode == 0
    text = (result.stdout or "") + (result.stderr or "")
    return ok, text


def route_dns_argv(tunnel_id: str, hostname: str, cloudflared: str = "cloudflared") -> list[str]:
    """The argv the owner would run to route DNS for the new hostname."""
    return [cloudflared, "tunnel", "route", "dns", tunnel_id, hostname]


def apply(
    config_path: Path,
    new_text: str,
    *,
    approved: bool,
    runner=subprocess.run,
    cloudflared: str = "cloudflared",
    now: datetime | None = None,
) -> Path:
    """Write the new config, validate it, back up the old one, and replace.

    Returns the backup path. Raises TunnelPlanError without `approved`.
    """
    if not approved:
        raise TunnelPlanError("adding a public hostname needs the owner's yes")

    _check_no_denied_ports_in_yaml(new_text)

    config_path = Path(config_path)
    mode = config_path.stat().st_mode & 0o777 if config_path.exists() else 0o600
    candidate = config_path.with_suffix(".candidate")
    try:
        candidate.write_text(new_text, encoding="utf-8")
        os.chmod(candidate, mode)

        ok, text = validate(candidate, runner=runner, cloudflared=cloudflared)
        if not ok:
            raise TunnelPlanError(f"cloudflared validation failed: {text}")

        if now is None:
            now = datetime.now(timezone.utc)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        backup = config_path.with_name(f"{config_path.name}.bak-{stamp}")
        backup.write_bytes(config_path.read_bytes())
        os.chmod(backup, mode)
        os.replace(candidate, config_path)
        return backup
    except BaseException:
        candidate.unlink(missing_ok=True)
        raise
