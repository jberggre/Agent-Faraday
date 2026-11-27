#!/usr/bin/env python3
"""Faraday hardware sensor MCP server — temperatures, disk and SQLite contention.

    python mcp_servers/system_health.py          # stdio MCP server
    python mcp_servers/system_health.py --self-test

The build spec (section 6) puts thermal polling in a daemon and the cluster
sentinel watches it from an edge node. Both need the same two numbers:
temperature and `sqlite_lock_wait_ms`. They are read in `faraday_ops.sensors` so
the watchdog, the sentinel and this server cannot disagree.

A reading that could not be taken is returned as `measured: false` with the
reason. It is never reported as 0 degrees, which is what the spec's reference
implementation did and why a blind sensor looked like a cool machine.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops import config as config_mod
from faraday_ops import sensors


def _disk_path() -> str | None:
    try:
        cfg = config_mod.load()
    except Exception:  # noqa: BLE001 - a missing config is not a sensor failure
        return None
    site = config_mod.get(cfg, "operator", "site", default={}) or {}
    return str(site.get("cwd") or "") or None


def health_snapshot() -> dict[str, Any]:
    """Every reading at one instant, each tagged measured or unavailable."""
    try:
        cfg = config_mod.load()
        db_path = config_mod.get(cfg, "storage", "sqlite_path")
    except Exception:  # noqa: BLE001
        db_path = None
    return sensors.snapshot(db_path=db_path, disk_path=_disk_path())


def temperature() -> dict[str, Any]:
    """CPU and GPU temperature, and which of the two is hotter."""
    cpu = sensors.cpu_temp_c()
    gpu = sensors.gpu_temp_c()
    hottest = sensors.hottest([cpu, gpu])
    return {
        "cpu": cpu.as_dict(),
        "gpu": gpu.as_dict(),
        "hottest_c": None if hottest is None else hottest.value,
        "hottest_source": None if hottest is None else hottest.name,
    }


def sqlite_lock_wait(timeout_ms: int = 2000) -> dict[str, Any]:
    """Time to acquire a write reservation on knowledge.db, in milliseconds."""
    try:
        cfg = config_mod.load()
        db_path = config_mod.get(cfg, "storage", "sqlite_path")
    except Exception:  # noqa: BLE001
        db_path = None
    return sensors.sqlite_lock_wait_ms(db_path, timeout_ms=max(50, int(timeout_ms))).as_dict()


def disk_usage(path: str | None = None) -> dict[str, Any]:
    """Free space on the volume holding the site or an explicit path."""
    target = path or _disk_path()
    if not target:
        return {
            "name": "disk_used_pct",
            "value": None,
            "unit": "%",
            "measured": False,
            "source": "",
            "detail": "no path given and operator.site.cwd is not configured",
        }
    return sensors.disk_used_pct(target).as_dict()


TOOLS = {
    "system_health.health_snapshot": health_snapshot,
    "system_health.temperature": temperature,
    "system_health.sqlite_lock_wait": sqlite_lock_wait,
    "system_health.disk_usage": disk_usage,
}


# --------------------------------------------------------------------------
# MCP wiring
# --------------------------------------------------------------------------
def _server_class():
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:  # mcp < 2
        from mcp.server.fastmcp import FastMCP

        return FastMCP


def build_server():  # pragma: no cover - requires the mcp SDK
    server = _server_class()("faraday-system-health")

    @server.tool()
    def health_snapshot_tool() -> str:
        """CPU/GPU temperature, SQLite lock wait and disk, each marked measured."""
        return json.dumps(health_snapshot(), indent=2)

    @server.tool()
    def temperature_tool() -> str:
        """CPU and GPU temperature in C, with the hotter of the two."""
        return json.dumps(temperature(), indent=2)

    @server.tool()
    def sqlite_lock_wait_tool(timeout_ms: int = 2000) -> str:
        """Milliseconds to acquire a write reservation on knowledge.db."""
        return json.dumps(sqlite_lock_wait(timeout_ms), indent=2)

    @server.tool()
    def disk_usage_tool(path: str | None = None) -> str:
        """Used percentage of the volume holding the site or a path."""
        return json.dumps(disk_usage(path), indent=2)

    return server


def main() -> int:  # pragma: no cover - entry point
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        print(json.dumps(health_snapshot(), indent=2))
        return 0
    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
