"""Remote nodes: one other machine that Faraday can host sites on.

A node dials out to this machine, so the Mac never needs a port forward, a
public address or an inbound firewall rule. The hub keeps the registry, hands
the node one job at a time over a long poll, and the node runs it and reports
back. The only thing a node is allowed to run is a static site: the deploy job
carries files and a site name, never a command line.

Two kinds of bearer token, both in the harness home at mode 0600:

* the owner token (`node.token`) may do everything: enqueue jobs, read results,
  list nodes and issue node tokens. It stays on the hub.
* a node token is issued for one node id (`faraday node issue --name mac`, or
  exchanged automatically by `faraday node join`). It may only register,
  claim and complete jobs as that node. The hub stores its SHA-256, never the
  token itself, and reissuing a node's token revokes the old one.

The hub speaks plain HTTP, so a token is readable to anyone who can sniff the
path between node and hub; bind the hub to loopback or a tailscale address.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import paths

TOKEN_NAME = "node.token"
NODE_TOKENS_NAME = "node_tokens.json"
REGISTRY_NAME = "nodes.json"
NODE_CONFIG_NAME = "node.json"
HUB_URL_NAME = "node.hub"
DEFAULT_PORT = 8788
MAX_NAME = 64


def now() -> str:
    return datetime.now(UTC).isoformat()


def token_path() -> Path:
    return paths.subdir("state") / TOKEN_NAME


def hub_url_path() -> Path:
    return paths.subdir("state") / HUB_URL_NAME


def save_hub_url(url: str) -> Path:
    """Record the address the local hub is listening on (mode 0600)."""
    target = hub_url_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".node-hub-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(url.strip() + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def load_hub_url() -> str:
    """Return the last recorded local hub URL, or '' when absent."""
    try:
        return hub_url_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_token(*, rotate: bool = False) -> str:
    """Return the hub/node bearer token, creating it (or replacing it) once."""
    target = token_path()
    if not rotate:
        try:
            existing = target.read_text(encoding="utf-8").strip()
        except OSError:
            existing = ""
        if existing:
            try:
                target.chmod(0o600)
            except OSError:
                pass
            return existing
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_urlsafe(32)
    fd, temporary = tempfile.mkstemp(prefix=".node-token-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    if rotate:
        # Rotating the host owner token invalidates any in-flight phone pairings.
        try:
            from .. import config as config_mod
            from ..remote.store import RemoteDeviceStore

            store_path = config_mod.data_dir({}) / "remote_devices.json"
            if store_path.is_file():
                RemoteDeviceStore(store_path).invalidate_pairings()
        except Exception:  # noqa: BLE001,S110 - best-effort invalidation
            pass
    return token


def read_token() -> str:
    try:
        return token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def read_token_or_create() -> str:
    return read_token() or ensure_token()


def node_tokens_path() -> Path:
    return paths.subdir("state") / NODE_TOKENS_NAME


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load_node_tokens() -> dict[str, str]:
    try:
        payload = json.loads(node_tokens_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    tokens = payload.get("tokens") if isinstance(payload, dict) else None
    if not isinstance(tokens, dict):
        return {}
    return {str(k): str(v) for k, v in tokens.items() if isinstance(v, str)}


def _save_node_tokens(tokens: dict[str, str]) -> None:
    target = node_tokens_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".node-tokens-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "tokens": tokens}, handle, indent=2, sort_keys=True)
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def issue_node_token(node_id: str) -> str:
    """A fresh token that may act only as `node_id`. Replaces (revokes) any older one."""
    wanted = clean_name(node_id)
    if not wanted:
        raise ValueError("a node name is required")
    token = secrets.token_urlsafe(32)
    tokens = _load_node_tokens()
    tokens[wanted] = _digest(token)
    _save_node_tokens(tokens)
    return token


def revoke_node_token(node_id: str) -> bool:
    """Forget a node's token. A device that still has it can no longer act."""
    wanted = clean_name(node_id)
    tokens = _load_node_tokens()
    if wanted not in tokens:
        return False
    del tokens[wanted]
    _save_node_tokens(tokens)
    return True


def node_for_token(token: str) -> str | None:
    """The node id a node token was issued for, or None."""
    if not token:
        return None
    given = _digest(token)
    found = None
    for node_id, digest in _load_node_tokens().items():
        if hmac.compare_digest(given, digest):
            found = node_id
    return found


def registry_path() -> Path:
    return paths.subdir("state") / REGISTRY_NAME


def load_registry() -> dict[str, Any]:
    try:
        payload = json.loads(registry_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "nodes": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("nodes"), dict):
        return {"version": 1, "nodes": {}}
    return payload


def save_registry(payload: dict[str, Any]) -> Path:
    target = registry_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".nodes-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def node_config_path() -> Path:
    return paths.home() / NODE_CONFIG_NAME


def load_node_config() -> dict[str, Any]:
    try:
        payload = json.loads(node_config_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_node_config(payload: dict[str, Any]) -> Path:
    """The node's own hub URL and token. It holds a secret, so mode 0600."""
    target = node_config_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".node-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def clean_name(value: Any, fallback: str = "") -> str:
    """A node or site name: letters, digits, dot, dash, underscore."""
    text = "".join(ch for ch in str(value or "").strip().lower() if ch.isalnum() or ch in "._-")
    text = text.strip("._-")[:MAX_NAME]
    return text or fallback


def default_node_name() -> str:
    return clean_name(socket.gethostname().split(".")[0], "node")


def local_address() -> str:
    """The address this machine would use to reach the LAN, best effort.

    Connecting a UDP socket sends no packet; it only asks the routing table which
    source address would be used. No network at all falls back to loopback.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            return str(probe.getsockname()[0])
    except OSError:
        return "127.0.0.1"


def urls_for(port: int) -> list[str]:
    address = local_address()
    if address in {"", "127.0.0.1"}:
        return [f"http://127.0.0.1:{port}"]
    return [f"http://{address}:{port}", f"http://127.0.0.1:{port}"]


__all__ = [
    "DEFAULT_PORT",
    "NODE_CONFIG_NAME",
    "clean_name",
    "default_node_name",
    "ensure_token",
    "issue_node_token",
    "node_for_token",
    "node_tokens_path",
    "load_node_config",
    "load_registry",
    "local_address",
    "now",
    "read_token",
    "read_token_or_create",
    "registry_path",
    "revoke_node_token",
    "save_node_config",
    "save_registry",
    "token_path",
    "urls_for",
]
