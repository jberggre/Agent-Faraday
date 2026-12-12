"""Host measurements for the control page.

Every number is measured or absent. The page can render an unknown, but it must
never be told that an unreadable /proc file is zero.
"""
from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

from faraday_ops import host_os

_CPU_LOCK = threading.Lock()
_CPU_LAST: tuple[int, int] | None = None


def _cpu_totals() -> tuple[int, int] | None:
    try:
        line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        return None
    fields = line.split()
    if not fields or fields[0] != "cpu":
        return None
    try:
        values = [int(value) for value in fields[1:]]
    except ValueError:
        return None
    if len(values) < 4:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def cpu() -> dict[str, Any]:
    """CPU utilisation since the previous call; the first call has no rate."""
    global _CPU_LAST
    if host_os.is_macos():
        load_data = host_os.cpu_load()
        if load_data is None:
            return {"util_pct": None, "detail": "loadavg unavailable"}
        cpus = load_data.get("cpus")
        load1 = load_data.get("load1")
        util_pct = None
        if isinstance(load1, (int, float)) and isinstance(cpus, int) and cpus > 0:
            util_pct = round(min(100.0, max(0.0, load1 / cpus * 100.0)), 1)
        return {"util_pct": util_pct, "detail": ""}
    current = _cpu_totals()
    if current is None:
        return {"util_pct": None, "detail": "/proc/stat is unavailable"}
    with _CPU_LOCK:
        previous = _CPU_LAST
        _CPU_LAST = current
    if previous is None:
        return {"util_pct": None, "detail": "first sample; the next refresh has a rate"}
    total = current[0] - previous[0]
    idle = current[1] - previous[1]
    if total <= 0:
        return {"util_pct": None, "detail": "no CPU time elapsed between samples"}
    return {
        "util_pct": round(max(0.0, min(100.0, (1.0 - idle / total) * 100.0)), 1),
        "detail": "",
    }


def _meminfo() -> dict[str, int] | None:
    try:
        lines = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    values: dict[str, int] = {}
    for line in lines:
        key, _, rest = line.partition(":")
        fields = rest.split()
        if not fields:
            continue
        try:
            values[key] = int(fields[0])
        except ValueError:
            continue
    return values


def memory() -> dict[str, Any]:
    if host_os.is_macos():
        data = host_os.memory()
        if data is None:
            return {"total_mb": None, "used_pct": None, "detail": "memory unavailable"}
        total_mb = data.get("total_mb")
        used_pct = data.get("used_pct")
        used_mb = data.get("used_mb")
        available_mb = None
        if isinstance(total_mb, (int, float)) and isinstance(used_mb, (int, float)):
            available_mb = round(total_mb - used_mb, 1)
        result = {
            "total_mb": total_mb,
            "available_mb": available_mb,
            "used_mb": used_mb,
            "used_pct": used_pct,
            "detail": "",
        }
        # Include swap keys if present in the underlying data
        if "swap_total_mb" in data:
            result["swap_total_mb"] = data["swap_total_mb"]
        if "swap_used_mb" in data:
            result["swap_used_mb"] = data["swap_used_mb"]
        return result
    values = _meminfo()
    if values is None:
        return {"total_mb": None, "used_pct": None, "detail": "/proc/meminfo is unavailable"}
    total_kb = values.get("MemTotal", 0)
    available_kb = values.get("MemAvailable", values.get("MemFree", 0))
    total_mb = round(total_kb / 1024.0, 1) if total_kb else None
    available_mb = round(available_kb / 1024.0, 1) if available_kb else 0.0
    used_mb = round((total_kb - available_kb) / 1024.0, 1) if total_kb else None
    used_pct = (
        round((1.0 - available_kb / total_kb) * 100.0, 1) if total_kb else None
    )
    swap_total_kb = values.get("SwapTotal", 0)
    swap_free_kb = values.get("SwapFree", 0)
    return {
        "total_mb": total_mb,
        "available_mb": available_mb,
        "used_mb": used_mb,
        "used_pct": used_pct,
        "swap_total_mb": round(swap_total_kb / 1024.0, 1) if swap_total_kb else 0.0,
        "swap_used_mb": round((swap_total_kb - swap_free_kb) / 1024.0, 1)
        if swap_total_kb
        else 0.0,
        "detail": "",
    }


def disk(paths: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw:
            continue
        path = str(Path(raw).expanduser())
        if path in seen:
            continue
        seen.add(path)
        try:
            usage = shutil.disk_usage(path)
        except OSError as exc:
            rows.append({"path": path, "available": False, "detail": str(exc)})
            continue
        used = usage.used
        rows.append(
            {
                "path": path,
                "available": True,
                "total_gb": round(usage.total / 1e9, 2),
                "free_gb": round(usage.free / 1e9, 2),
                "used_gb": round(used / 1e9, 2),
                "used_pct": round(used / usage.total * 100.0, 1) if usage.total else None,
                "detail": "",
            }
        )
    return rows


def uptime_s() -> float | None:
    if host_os.is_macos():
        return host_os.uptime_s()
    try:
        raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        return round(float(raw), 1)
    except (OSError, IndexError, ValueError):
        return None


def load() -> dict[str, Any]:
    if host_os.is_macos():
        data = host_os.cpu_load()
        if data is None:
            return {"load_1": None, "load_5": None, "load_15": None, "detail": "loadavg unavailable"}
        return {
            "load_1": round(float(data["load1"]), 2),
            "load_5": round(float(data["load5"]), 2),
            "load_15": round(float(data["load15"]), 2),
            "detail": "",
        }
    try:
        one, five, fifteen = os.getloadavg()
    except (OSError, AttributeError):
        return {"load_1": None, "load_5": None, "load_15": None, "detail": "loadavg unavailable"}
    return {
        "load_1": round(one, 2),
        "load_5": round(five, 2),
        "load_15": round(fifteen, 2),
        "detail": "",
    }


def read(*, disk_paths: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    load_data = load()
    cpu_data = cpu()
    cpu_count = os.cpu_count()
    if host_os.is_macos():
        mac = host_os.cpu_load()
        if mac and isinstance(mac.get("cpus"), int):
            cpu_count = mac["cpus"]
    load_one = load_data.get("load_1")
    load_pct = (
        round(load_one / cpu_count * 100.0, 1)
        if isinstance(load_one, (int, float)) and cpu_count
        else None
    )
    return {
        "cpu": {**cpu_data, "count": cpu_count, "load_pct": load_pct},
        "memory": memory(),
        "disk": disk(disk_paths),
        "load": load_data,
        "uptime_s": uptime_s(),
        "battery": host_os.battery(),
    }
