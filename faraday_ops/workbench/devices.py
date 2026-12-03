"""Other computers, as the workbench sees them: pair, check, publish, forget.

A device joins through the node hub in faraday_ops.node. This module is the
owner-facing layer: it can open that hub from inside the workbench, hand out a
join code, list the devices it has seen, publish one project as a static site,
and revoke a device.

What a device can do is deliberately small: host a static website. Helper
(subagent) routing is not implemented on the node yet, so every payload marks it
as planned instead of pretending. The join code only ever lets one named device
host sites; it cannot run commands on this computer.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..node import agent as agent_mod
from ..node import hub as hub_mod
from ..node import identity

ONLINE_WINDOW_S = 90.0
PROBE_TIMEOUT_S = 0.6
PUBLISH_TIMEOUT_S = 180.0
PLANNED = ({"id": "run-helpers", "label": "Runs helpers", "planned": True},)


class DeviceError(RuntimeError):
    """A device action that cannot be done. The message is safe to show the owner."""


_lock = threading.Lock()
_hub: hub_mod.HubServer | None = None
_bound: tuple[str, int] = ("", 0)
_scope = ""


def _age_seconds(stamp: Any) -> float | None:
    text = str(stamp or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - moment).total_seconds())


def _human_age(age: float | None) -> str:
    if age is None:
        return "never seen"
    if age < ONLINE_WINDOW_S:
        return "just now"
    if age < 3600:
        return f"{int(age // 60)} min ago"
    if age < 86400:
        return f"{int(age // 3600)} h ago"
    return f"{int(age // 86400)} d ago"


def _local_url() -> str:
    with _lock:
        if _hub is None:
            return ""
        host, port = _bound
    return f"http://{host}:{port}"


def _probe_urls() -> list[str]:
    port = identity.DEFAULT_PORT
    loopback = f"http://127.0.0.1:{port}"
    lan = f"http://{identity.local_address()}:{port}"
    return [loopback] if lan == loopback else [loopback, lan]


def _rows() -> tuple[str, list[dict[str, Any]], str]:
    """The hub URL, the node rows, and the reason when the hub did not answer."""
    with _lock:
        hub = _hub
    if hub is not None:
        return _local_url(), list(hub.hub.nodes()), ""
    token = identity.read_token()
    if not token:
        return "", [], "no hub token on this computer yet"
    problem = ""
    for candidate in _probe_urls():
        try:
            rows = hub_mod.HubClient(candidate, token, timeout=PROBE_TIMEOUT_S).nodes()
        except hub_mod.HubError as exc:
            problem = str(exc)
        else:
            return candidate, rows, ""
    return "", [], problem


def _device_row(row: dict[str, Any]) -> dict[str, Any] | None:
    name = identity.clean_name(row.get("name") or row.get("node_id") or "")
    if not name:
        return None
    age = _age_seconds(row.get("last_seen"))
    online = age is not None and age <= ONLINE_WINDOW_S
    platform = " ".join(
        part for part in (str(row.get("platform") or ""), str(row.get("machine") or "")) if part
    ).strip()
    capabilities = {str(item) for item in row.get("capabilities") or []}
    can: list[dict[str, Any]] = []
    if "static-site" in capabilities or not capabilities:
        can.append({"id": "host-sites", "label": "Hosts websites", "planned": False})
    return {
        "id": name,
        "name": name,
        "label": " ".join(part.capitalize() for part in name.split("-")),
        "online": online,
        "platform": platform or "Unknown device",
        "hostname": str(row.get("hostname") or ""),
        "address": str(row.get("address") or ""),
        "last_seen": str(row.get("last_seen") or ""),
        "last_seen_ago": _human_age(age),
        "can": can,
        "planned": [dict(item) for item in PLANNED],
    }


def status() -> dict[str, Any]:
    """Everything the Devices page needs in one answer, including why not."""
    base, rows, problem = _rows()
    if not rows:
        stored = identity.load_registry().get("nodes")
        if isinstance(stored, dict):
            rows = list(stored.values())
    devices = [item for item in (_device_row(row) for row in rows) if item]
    devices.sort(key=lambda item: (not item["online"], item["name"]))
    with _lock:
        started_here = _hub is not None
        scope = _scope
    port = identity.DEFAULT_PORT
    urls = identity.urls_for(port)
    reachable = [url for url in urls if url != base]
    return {
        "ok": True,
        "hub": {
            "running": bool(base),
            "url": base,
            "urls": [base, *reachable] if base else urls,
            "scope": scope or ("network" if base and "127.0.0.1" not in base else "local"),
            "started_here": started_here,
            "problem": "" if base else problem,
            "this_computer": identity.default_node_name(),
        },
        "devices": devices,
    }


def start_hub(*, scope: str = "local", port: int = 0) -> dict[str, Any]:
    """Open the hub from inside the workbench, once, and describe it."""
    global _hub, _bound, _scope
    current = status()
    if current["hub"]["running"]:
        return current
    # Other devices can reach the hub only when the owner chose "network" by name.
    wanted_scope = "network" if str(scope or "").strip().lower() == "network" else "local"
    host = "127.0.0.1" if wanted_scope == "local" else (identity.local_address() or "127.0.0.1")
    token = identity.read_token_or_create()
    server = hub_mod.HubServer(
        host=host, port=int(port or 0) or identity.DEFAULT_PORT, token=token
    )
    try:
        bound_host, bound_port = server.start()
    except OSError as exc:
        raise DeviceError(
            f"Faraday could not open port {identity.DEFAULT_PORT} for other devices. "
            "Another program may already be using it."
        ) from exc
    with _lock:
        _hub, _bound, _scope = server, (bound_host, bound_port), wanted_scope
    return status()


def stop_hub() -> dict[str, Any]:
    """Close a hub this process opened. A terminal hub is left alone."""
    global _hub, _bound, _scope
    with _lock:
        server = _hub
    if server is None:
        current = status()
        return {
            **current,
            "stopped": False,
            "reason": "This hub was started in a terminal, so stop it there.",
        }
    server.close()
    with _lock:
        _hub = None
        _bound = ("", 0)
        _scope = ""
    return {**status(), "stopped": True}


def pair(name: str) -> dict[str, Any]:
    """A join code and the three commands another device needs."""
    wanted = identity.clean_name(name)
    if not wanted:
        raise DeviceError('Give the other device a name, such as "mac" or "studio".')
    # Pairing never opens the hub by itself: listening beyond this computer is the
    # owner's own choice, made with "Open for devices".
    hub = status()["hub"]
    if not hub["running"]:
        raise DeviceError('Press "Open for devices" first, then pair the device.')
    token = identity.issue_node_token(wanted)
    url = str(hub["url"])
    warning = ""
    if url.startswith("http://127.") or url.startswith("http://localhost"):
        warning = (
            "This hub only listens on this computer, so another device cannot reach it. "
            "Restart it with the network option."
        )
    return {
        "ok": True,
        "name": wanted,
        "hub": url,
        "token": token,
        "warning": warning,
        "steps": [
            {
                "title": "Install Faraday on that device",
                "detail": "Use the same install you used on this computer.",
                "command": "",
            },
            {
                "title": "Join this computer",
                "detail": "Run this there. When it asks for a token, paste the join code.",
                "command": f"faraday node join --hub {url} --name {wanted}",
            },
            {
                "title": "Keep it connected",
                "detail": "Leave this running while you want the device available.",
                "command": "faraday node serve",
            },
        ],
    }


def forget(name: str) -> dict[str, Any]:
    """Revoke a device token and drop it from the last-seen list."""
    wanted = identity.clean_name(name)
    if not wanted:
        raise DeviceError("Choose the device to remove.")
    revoked = identity.revoke_node_token(wanted)
    payload = identity.load_registry()
    nodes = payload.get("nodes")
    forgotten = False
    if isinstance(nodes, dict) and wanted in nodes:
        nodes.pop(wanted, None)
        identity.save_registry(payload)
        forgotten = True
    if not revoked and not forgotten:
        raise DeviceError(f'No device named "{wanted}" is connected.')
    return {"ok": True, "removed": wanted, **status()}


def _client(timeout: float = 10.0) -> hub_mod.HubClient:
    current = status()
    hub = current["hub"]
    if not hub["running"]:
        raise DeviceError("Devices are not connected yet. Open the hub and connect one first.")
    return hub_mod.HubClient(
        str(hub["url"]), identity.read_token_or_create(), timeout=max(5.0, timeout)
    )


def _run(
    device: str,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float,
) -> dict[str, Any]:
    wanted = identity.clean_name(device)
    if not wanted:
        raise DeviceError("Choose a device first.")
    try:
        return _client(timeout)._run(wanted, kind, payload or {}, timeout=timeout)
    except hub_mod.HubError as exc:
        raise DeviceError(str(exc)) from exc


def ping(device: str) -> dict[str, Any]:
    return {"ok": True, "device": device, "answer": _run(device, "ping", timeout=10.0)}


def sites(device: str) -> dict[str, Any]:
    result = _run(device, "sites", timeout=10.0)
    return {"ok": True, "device": device, "sites": list(result.get("sites") or [])}


def stop_site(device: str, site: str) -> dict[str, Any]:
    wanted = identity.clean_name(site)
    if not wanted:
        raise DeviceError("Choose the website to stop.")
    result = _run(device, "stop", {"site": wanted}, timeout=10.0)
    return {"ok": True, "device": device, **result}


def publish(
    directory: Path,
    *,
    device: str,
    site: str = "",
    public: bool = False,
) -> dict[str, Any]:
    """Send one project to a device and return the address it is served at."""
    try:
        files = agent_mod.collect_files(directory)
    except agent_mod.NodeError as exc:
        raise DeviceError(str(exc)) from exc
    name = identity.clean_name(site or directory.name, "site")
    result = _run(
        device,
        "deploy",
        {"site": name, "files": files, "bind": "0.0.0.0" if public else "127.0.0.1"},
        timeout=PUBLISH_TIMEOUT_S,
    )
    return {"ok": True, "device": identity.clean_name(device), "site": name, **result}


__all__ = [
    "DeviceError",
    "forget",
    "pair",
    "ping",
    "publish",
    "sites",
    "start_hub",
    "status",
    "stop_hub",
    "stop_site",
]
