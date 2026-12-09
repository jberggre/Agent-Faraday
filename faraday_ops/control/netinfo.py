"""Read-only network probes for the Faraday network page.

All commands are optional: a missing `ss`, `ip`, `tailscale` or cloudflared
config produces `available: false` with the reason, never a fabricated value.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .. import config as config_mod

_NET_LOCK = threading.Lock()
_NET_LAST: tuple[float, dict[str, tuple[int, int]]] | None = None
_PROC_RE = re.compile(r'\("([^"]+)",pid=(\d+)')
DEFAULT_TUNNEL_UNIT = "cloudflared-tunnel"


def _run(argv: list[str], *, timeout: float = 5.0) -> subprocess.CompletedProcess[str] | None:
    if not shutil.which(argv[0]):
        return None
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def http_probe(url: str, *, timeout: float = 4.0) -> dict[str, Any]:
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": "faraday-control/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            response.read(512)
        elapsed = round((time.monotonic() - started) * 1000.0, 1)
        return {
            "ok": 200 <= status < 400,
            "status": status,
            "ms": elapsed,
            "error": "" if 200 <= status < 400 else f"HTTP {status}",
        }
    except urllib.error.HTTPError as exc:
        elapsed = round((time.monotonic() - started) * 1000.0, 1)
        return {"ok": False, "status": int(exc.code), "ms": elapsed, "error": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 - a probe reports its failure
        elapsed = round((time.monotonic() - started) * 1000.0, 1)
        return {
            "ok": False,
            "status": None,
            "ms": elapsed,
            "error": f"{type(exc).__name__}: {exc}",
        }


def parse_ss(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        local = fields[3]
        if local.startswith("["):
            host, _, port = local.rpartition(":")
            host = host.strip("[]")
        else:
            host, _, port = local.rpartition(":")
        try:
            port_number = int(port)
        except ValueError:
            continue
        proc = _PROC_RE.search(line)
        if host in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            exposure = "loopback"
        elif host in ("0.0.0.0", "::", "*"):
            exposure = "all"
        else:
            exposure = "lan"
        rows.append(
            {
                "port": port_number,
                "bind": host,
                "exposure": exposure,
                "process": proc.group(1) if proc else None,
                "pid": int(proc.group(2)) if proc else None,
                "raw": " ".join(fields),
            }
        )
    return sorted(rows, key=lambda row: (row["port"], row["bind"]))


def listeners() -> dict[str, Any]:
    result = _run(["ss", "-H", "-lntp"])
    if result is None:
        return {"available": False, "detail": "ss is unavailable", "rows": []}
    if result.returncode != 0:
        return {
            "available": False,
            "detail": (result.stderr or "ss failed").strip(),
            "rows": [],
        }
    return {"available": True, "detail": "", "rows": parse_ss(result.stdout or "")}


def parse_ip_brief(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        rows.append(
            {
                "name": fields[0],
                "state": fields[1],
                "addresses": fields[2:],
            }
        )
    return rows


def interfaces() -> dict[str, Any]:
    result = _run(["ip", "-brief", "addr"])
    if result is None:
        return {"available": False, "detail": "ip is unavailable", "rows": []}
    if result.returncode != 0:
        return {"available": False, "detail": (result.stderr or "ip failed").strip(), "rows": []}
    return {"available": True, "detail": "", "rows": parse_ip_brief(result.stdout or "")}


def routes() -> dict[str, Any]:
    result = _run(["ip", "route"])
    if result is None:
        return {"available": False, "detail": "ip is unavailable", "rows": []}
    if result.returncode != 0:
        return {"available": False, "detail": (result.stderr or "ip failed").strip(), "rows": []}
    rows = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    default = next((line for line in rows if line.startswith("default ")), None)
    return {"available": True, "detail": "", "default": default, "rows": rows}


def parse_resolv(text: str) -> dict[str, Any]:
    nameservers: list[str] = []
    search: list[str] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "nameserver":
            nameservers.append(fields[1])
        elif len(fields) >= 2 and fields[0] == "search":
            search.extend(fields[1:])
    return {"nameservers": nameservers, "search": search}


def dns() -> dict[str, Any]:
    try:
        text = Path("/etc/resolv.conf").read_text(encoding="utf-8")
    except OSError as exc:
        return {"available": False, "detail": str(exc), "nameservers": [], "search": []}
    return {"available": True, "detail": "", **parse_resolv(text)}


def parse_netdev(text: str) -> dict[str, tuple[int, int]]:
    rows: dict[str, tuple[int, int]] = {}
    for line in text.splitlines():
        if ":" not in line or line.lstrip().startswith("Inter-|"):
            continue
        name, rest = line.split(":", 1)
        fields = rest.split()
        if len(fields) < 9:
            continue
        try:
            rows[name.strip()] = (int(fields[0]), int(fields[8]))
        except ValueError:
            continue
    return rows


def netdev() -> dict[str, Any]:
    global _NET_LAST
    try:
        text = Path("/proc/net/dev").read_text(encoding="utf-8")
    except OSError as exc:
        return {"available": False, "detail": str(exc), "interfaces": []}
    current = parse_netdev(text)
    now = time.monotonic()
    with _NET_LOCK:
        previous = _NET_LAST
        _NET_LAST = (now, current)
    elapsed = (now - previous[0]) if previous else 0.0
    rows: list[dict[str, Any]] = []
    for name, (rx, tx) in sorted(current.items()):
        row: dict[str, Any] = {"name": name, "rx_bytes": rx, "tx_bytes": tx}
        if previous and elapsed > 0 and name in previous[1]:
            old_rx, old_tx = previous[1][name]
            row["rx_bps"] = round(max(0, rx - old_rx) / elapsed, 1)
            row["tx_bps"] = round(max(0, tx - old_tx) / elapsed, 1)
        else:
            row["rx_bps"] = None
            row["tx_bps"] = None
        rows.append(row)
    return {
        "available": True,
        "detail": "" if previous else "first sample; the next refresh has rates",
        "interfaces": rows,
    }


REDACTED = "[redacted]"
_SECRET_FLAG = re.compile(
    r"(?P<flag>--?(?:token|password|passwd|secret|api[-_]?key|auth)\b)(?P<sep>=|\s+)(?P<value>\S+)",
    re.IGNORECASE,
)
_AUTH_HEADER = re.compile(
    r"(?P<head>Authorization:\s*(?:(?:Bearer|Basic|Token|Digest)\s+)?)(?P<value>[^'\"\s]+)",
    re.IGNORECASE,
)
_SECRET_ENV = re.compile(
    r"\b(?P<name>[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD))=(?P<value>\S+)",
    re.IGNORECASE,
)


def redact_args(args: str) -> str:
    """Mask secrets in a command line before it leaves the host.

    The snapshot reaches the owner's browser through the site proxy, so a
    `--token`, a password flag, an Authorization header or a `*_KEY=`/`*_TOKEN=`
    assignment on any matching process must not travel with it.
    """
    args = _SECRET_FLAG.sub(lambda m: f"{m['flag']}{m['sep']}{REDACTED}", args)
    args = _AUTH_HEADER.sub(lambda m: f"{m['head']}{REDACTED}", args)
    return _SECRET_ENV.sub(lambda m: f"{m['name']}={REDACTED}", args)


def processes() -> dict[str, Any]:
    result = _run(["ps", "-eo", "pid=,ppid=,etime=,comm=,args="])
    if result is None or result.returncode != 0:
        return {
            "available": False,
            "detail": "ps is unavailable" if result is None else (result.stderr or "ps failed").strip(),
            "rows": [],
        }
    rows: list[dict[str, Any]] = []
    pattern = re.compile(r"node|ollama|cloudflared|hermes|faraday|python", re.IGNORECASE)
    for line in (result.stdout or "").splitlines():
        fields = line.split(None, 4)
        if len(fields) < 5:
            continue
        pid_text, ppid_text, etime, comm, args = fields
        if not pattern.search(f"{comm} {args}"):
            continue
        try:
            pid = int(pid_text)
            ppid = int(ppid_text)
        except ValueError:
            continue
        cwd = None
        try:
            cwd = str(Path(f"/proc/{pid}/cwd").resolve())
        except OSError:
            pass
        rows.append(
            {
                "pid": pid,
                "ppid": ppid,
                "etime": etime,
                "comm": comm,
                "args": redact_args(args)[:300],
                "cwd": cwd,
            }
        )
    return {"available": True, "detail": "", "rows": rows[:40]}


def _json_url(url: str, *, timeout: float = 2.5) -> tuple[Any | None, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "faraday-control/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), ""
    except Exception as exc:  # noqa: BLE001 - the probe reports its failure
        return None, f"{type(exc).__name__}: {exc}"


def ollama(host: str) -> dict[str, Any]:
    if not host:
        return {"available": False, "detail": "models.local_ollama_host is empty"}
    base = host if "://" in host else f"http://{host}"
    base = base.rstrip("/")
    ps, ps_error = _json_url(f"{base}/api/ps")
    tags, tags_error = _json_url(f"{base}/api/tags")
    running: list[dict[str, Any]] = []
    installed: list[str] = []
    if isinstance(ps, dict):
        for model in ps.get("models") or []:
            if not isinstance(model, dict):
                continue
            running.append(
                {
                    "name": model.get("name") or model.get("model") or "unknown",
                    "size_bytes": model.get("size"),
                    "size_vram_bytes": model.get("size_vram"),
                    "expires_at": model.get("expires_at"),
                    "family": (model.get("details") or {}).get("family"),
                    "parameter_size": (model.get("details") or {}).get("parameter_size"),
                }
            )
    if isinstance(tags, dict):
        installed = [
            str(model.get("name"))
            for model in tags.get("models") or []
            if isinstance(model, dict) and model.get("name")
        ]
    return {
        "available": isinstance(ps, dict) or isinstance(tags, dict),
        "host": host,
        "detail": ps_error or tags_error,
        "running": running,
        "installed": installed,
    }


def llama_cpp(host: str) -> dict[str, Any]:
    if not host:
        return {"available": False, "detail": "models.local_llama_host is not configured"}
    base = host if "://" in host else f"http://{host}"
    base = base.rstrip("/")
    root = base[:-3] if base.endswith("/v1") else base
    running_payload, run_err = _json_url(f"{root}/running")
    models_payload, mod_err = _json_url(f"{root}/v1/models")
    running: list[dict[str, Any]] = []
    if isinstance(running_payload, dict):
        for item in running_payload.get("running") or []:
            if isinstance(item, dict):
                running.append(
                    {
                        "name": item.get("model") or item.get("name") or "unknown",
                        "state": item.get("state") or "running",
                    }
                )
    installed: list[str] = []
    if isinstance(models_payload, dict):
        installed = [
            str(m.get("id"))
            for m in models_payload.get("data") or []
            if isinstance(m, dict) and m.get("id")
        ]
    from .. import gpu as gpu_mod

    reading = gpu_mod.read_gpu()
    return {
        "available": isinstance(running_payload, dict) or isinstance(models_payload, dict),
        "host": root,
        "detail": run_err or mod_err,
        "running": running,
        "installed": installed,
        "vram": reading.as_dict(),
    }


def tailscale() -> dict[str, Any]:
    if not shutil.which("tailscale"):
        return {"available": False, "detail": "tailscale is not installed"}
    result = _run(["tailscale", "status", "--json"], timeout=5.0)
    if result is None or result.returncode != 0:
        return {
            "available": False,
            "detail": "tailscale status failed"
            if result is None
            else (result.stderr or "tailscale status failed").strip(),
        }
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {"available": False, "detail": f"tailscale JSON: {exc}"}
    if not isinstance(payload, dict):
        return {"available": False, "detail": "tailscale status returned a non-object JSON value"}
    peers = payload.get("Peer") or {}
    self_info = payload.get("Self") or {}
    if not isinstance(self_info, dict):
        self_info = {}
    return {
        "available": True,
        "detail": "",
        "backend_state": payload.get("BackendState"),
        "self": self_info.get("HostName"),
        "dns_name": self_info.get("DNSName"),
        "online": bool(self_info.get("Online")),
        "peers": len(peers) if isinstance(peers, dict) else 0,
        "magic_dns": payload.get("MagicDNSSuffix"),
    }


def wireguard() -> dict[str, Any]:
    """Read-only summary of WireGuard interfaces and peers, without key material."""
    if not shutil.which("wg"):
        return {"available": False, "detail": "wireguard-tools not installed", "interfaces": []}
    result = _run(["wg", "show", "all", "dump"], timeout=4.0)
    if result is None or result.returncode != 0:
        detail = "wg show failed" if result is None else (result.stderr or "wg show failed").strip()
        return {"available": False, "detail": detail, "interfaces": []}
    by_iface: dict[str, dict[str, Any]] = {}
    for line in (result.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 5:
            iface, _, _, port, _ = parts
            by_iface[iface] = {"name": iface, "listen_port": port, "peers": 0}
        elif len(parts) >= 4:
            iface = parts[0]
            bucket = by_iface.setdefault(iface, {"name": iface, "listen_port": "", "peers": 0})
            bucket["peers"] += 1
    return {"available": True, "detail": "", "interfaces": list(by_iface.values())}


def cloudflared_ingress() -> dict[str, Any]:
    base = Path.home() / ".cloudflared" / "tunnels"
    candidates = sorted(base.glob("*/config.yaml")) if base.is_dir() else []
    if not candidates:
        return {"available": False, "detail": "no cloudflared tunnel config found", "hostnames": []}
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - PyYAML is pinned
        return {"available": False, "detail": str(exc), "hostnames": []}
    chosen_path: Path | None = None
    chosen_payload: dict[str, Any] | None = None
    last_error = ""
    for candidate in reversed(candidates):
        try:
            payload = yaml.safe_load(candidate.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - config may be malformed
            detail = getattr(exc, "problem", None) or str(exc).splitlines()[0]
            last_error = f"{candidate.name}: {detail}"
            continue
        if isinstance(payload, dict):
            if isinstance(payload.get("ingress"), list):
                chosen_path, chosen_payload = candidate, payload
                break
            if chosen_payload is None:
                chosen_path, chosen_payload = candidate, payload
    if chosen_path is None or chosen_payload is None:
        return {
            "available": False,
            "detail": last_error or "cloudflared tunnel config could not be read",
            "hostnames": [],
        }
    path = chosen_path
    payload = chosen_payload
    ingress = payload.get("ingress") if isinstance(payload, dict) else None
    hostnames: list[str] = []
    services: list[dict[str, str]] = []
    for entry in ingress or []:
        if not isinstance(entry, dict):
            continue
        hostname = entry.get("hostname")
        service = entry.get("service")
        if hostname:
            hostnames.append(str(hostname))
        if service:
            services.append(
                {"hostname": str(hostname or ""), "service": str(service)}
            )
    return {
        "available": True,
        "detail": "",
        "path": str(path),
        "hostnames": hostnames,
        "services": services,
    }


def _unit_state(unit: str) -> dict[str, Any]:
    if not unit:
        return {"active": "unknown", "detail": "no tunnel unit configured"}
    result = _run(["systemctl", "--user", "is-active", unit], timeout=4.0)
    if result is None:
        return {"active": "unknown", "detail": "systemctl is unavailable"}
    state = (result.stdout or "").strip() or (result.stderr or "").strip() or "unknown"
    return {"active": state, "detail": "" if result.returncode == 0 else state}


def snapshot(cfg: dict[str, Any]) -> dict[str, Any]:
    tunnel_cfg = config_mod.get(cfg, "operator", "tunnel", default={}) or {}
    if not isinstance(tunnel_cfg, dict):
        tunnel_cfg = {}
    tunnel_unit = str(tunnel_cfg.get("unit") or DEFAULT_TUNNEL_UNIT)
    tunnel_state = _unit_state(tunnel_unit)
    public_url = str(config_mod.public_site(cfg, "public_url", default="") or "")
    public_http = http_probe(public_url, timeout=4.0) if public_url else {
        "ok": False,
        "status": None,
        "ms": None,
        "error": f"{config_mod.PUBLIC_URL_SETTING} is not configured",
    }
    ollama_host = str(config_mod.get(cfg, "models", "local_ollama_host", default="") or "")
    llama_host = str(config_mod.get(cfg, "models", "local_llama_host", default="") or "")
    return {
        "tunnel": {
            "unit": tunnel_unit,
            "active": tunnel_state["active"] in ("active", "activating", "reloading"),
            "state": tunnel_state["active"],
            "detail": tunnel_state["detail"],
            "ingress": cloudflared_ingress(),
            "public_url": public_url,
            "public_http": public_http,
        },
        "listeners": listeners(),
        "interfaces": interfaces(),
        "routes": routes(),
        "dns": dns(),
        "netdev": netdev(),
        "processes": processes(),
        "ollama": ollama(ollama_host),
        "llama_cpp": llama_cpp(llama_host),
        "tailscale": tailscale(),
        "wireguard": wireguard(),
        "edge": {
            "available": False,
            "state": "planned",
            "detail": "edge_sentinel is not part of this build; no live check exists",
        },
    }
