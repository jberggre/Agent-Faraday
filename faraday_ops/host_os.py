from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

Run = Callable[[list[str]], str]


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_windows() -> bool:
    return sys.platform.startswith("win")


def default_run(argv: list[str]) -> str:
    try:
        result = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return result.stdout or ""


def _run(run: Run | None, argv: list[str]) -> str:
    runner = default_run if run is None else run
    try:
        return runner(list(argv)) or ""
    except Exception:  # noqa: BLE001 - boundary: never raise
        return ""


def cpu_load(run: Run | None = None) -> dict[str, Any] | None:
    try:
        loadavg = _run(run, ["sysctl", "-n", "vm.loadavg"])
        ncpu = _run(run, ["sysctl", "-n", "hw.ncpu"])
        if not loadavg or not ncpu:
            return None
        match = re.search(r"\{\s*([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s*\}", loadavg)
        if not match:
            return None
        cpus = int(ncpu.strip())
        return {
            "load1": float(match.group(1)),
            "load5": float(match.group(2)),
            "load15": float(match.group(3)),
            "cpus": cpus,
        }
    except Exception:  # noqa: BLE001 - boundary: never raise
        return None


def _parse_vm_stat(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for key in ("Pages free", "Pages inactive", "Pages speculative"):
        match = re.search(rf"^{re.escape(key)}:\s*(\d+)\.?", text, re.MULTILINE)
        if match:
            values[key] = int(match.group(1))
    return values


def memory(run: Run | None = None) -> dict[str, Any] | None:
    try:
        memsize = _run(run, ["sysctl", "-n", "hw.memsize"])
        vm_stat = _run(run, ["vm_stat"])
        if not memsize or not vm_stat:
            return None
        total_bytes = int(memsize.strip())
        page_match = re.search(r"page size of (\d+) bytes", vm_stat)
        if not page_match:
            return None
        page_size = int(page_match.group(1))
        pages = _parse_vm_stat(vm_stat)
        needed = ("Pages free", "Pages inactive", "Pages speculative")
        if any(key not in pages for key in needed):
            return None
        free_pages = sum(pages[key] for key in needed)
        used_pct = round((1 - (free_pages * page_size / total_bytes)) * 100, 1)
        total_mb = round(total_bytes / 1048576, 1)
        used_mb = round(total_mb - (free_pages * page_size / 1048576), 1)
        result = {
            "total_mb": total_mb,
            "used_mb": used_mb,
            "used_pct": used_pct,
        }
        # Try to read swap info; if it fails, omit the keys
        try:
            swap_text = _run(run, ["sysctl", "-n", "vm.swapusage"])
            if swap_text:
                # Parse "total = 2048.00M  used = 512.50M  free = 1535.50M"
                total_match = re.search(r"total\s*=\s*([0-9.]+)M", swap_text)
                used_match = re.search(r"used\s*=\s*([0-9.]+)M", swap_text)
                if total_match:
                    result["swap_total_mb"] = float(total_match.group(1))
                if used_match:
                    result["swap_used_mb"] = float(used_match.group(1))
        except Exception:  # noqa: BLE001, S110 - boundary: swap info is optional
            pass
        return result
    except Exception:  # noqa: BLE001 - boundary: never raise
        return None


def uptime_s(run: Run | None = None, now: float | None = None) -> float | None:
    try:
        text = _run(run, ["sysctl", "-n", "kern.boottime"])
        if not text:
            return None
        match = re.search(r"sec\s*=\s*(\d+)", text)
        if not match:
            return None
        boot_sec = int(match.group(1))
        current = time.time() if now is None else now
        return float(current - boot_sec)
    except Exception:  # noqa: BLE001 - boundary: never raise
        return None


def _read_sys_file(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _linux_battery(power_supply: Path) -> dict[str, Any] | None:
    try:
        candidates = sorted(power_supply.glob("BAT*"))
        if not candidates:
            return None
        base = candidates[0]
        capacity = _read_sys_file(base / "capacity")
        status = (_read_sys_file(base / "status") or "").strip()
        if capacity is None or not status:
            return None
        percent = int(capacity)
        charging = status.lower() == "charging"
        on_ac = status.lower() in {"charging", "full", "not charging"}
        cycle_count_raw = _read_sys_file(base / "cycle_count")
        cycle_count = int(cycle_count_raw) if cycle_count_raw and cycle_count_raw.isdigit() else None
        full_raw = _read_sys_file(base / "energy_full") or _read_sys_file(base / "charge_full")
        design_raw = _read_sys_file(base / "energy_full_design") or _read_sys_file(base / "charge_full_design")
        health_pct = None
        if full_raw and design_raw:
            full = float(full_raw)
            design = float(design_raw)
            if design > 0:
                health_pct = round(full / design * 100)
        data: dict[str, Any] = {
            "percent": percent,
            "charging": charging,
            "on_ac": on_ac,
        }
        if cycle_count is not None:
            data["cycle_count"] = cycle_count
        if health_pct is not None:
            data["health_pct"] = health_pct
        return data
    except Exception:  # noqa: BLE001 - boundary: never raise
        return None


def _parse_pmset(text: str) -> dict[str, Any] | None:
    if "InternalBattery" not in text:
        return None
    on_ac = "AC Power" in text
    percent_match = re.search(r"(\d+)%", text)
    if not percent_match:
        return None
    percent = int(percent_match.group(1))
    lower = text.lower()
    charging = "charging" in lower and "discharging" not in lower and "not charging" not in lower
    if "discharging" in lower:
        charging = False
    return {"percent": percent, "charging": charging, "on_ac": on_ac}


def _parse_ioreg(text: str) -> dict[str, Any]:
    def find_int(key: str) -> int | None:
        match = re.search(rf'"{re.escape(key)}"\s*=\s*(\d+)', text)
        return int(match.group(1)) if match else None

    data: dict[str, Any] = {}
    cycle_count = find_int("CycleCount")
    if cycle_count is not None:
        data["cycle_count"] = cycle_count
    design = find_int("DesignCapacity")
    max_capacity = find_int("AppleRawMaxCapacity")
    if max_capacity is None:
        max_capacity = find_int("MaxCapacity")
    if max_capacity is not None and design:
        # If MaxCapacity is small (<=100), it's likely a percentage, not a raw capacity
        if max_capacity <= 100:
            data["health_pct"] = max_capacity
        else:
            data["health_pct"] = round(max_capacity / design * 100)
    return data


def _macos_battery(run: Run | None) -> dict[str, Any] | None:
    try:
        pmset = _run(run, ["pmset", "-g", "batt"])
        base = _parse_pmset(pmset)
        if base is None:
            return None
        ioreg = _run(run, ["ioreg", "-rc", "AppleSmartBattery"])
        if ioreg:
            base.update(_parse_ioreg(ioreg))
        return base
    except Exception:  # noqa: BLE001 - boundary: never raise
        return None


def battery(
    run: Run | None = None,
    power_supply: Path = Path("/sys/class/power_supply"),
) -> dict[str, Any] | None:
    if is_macos():
        return _macos_battery(run)
    if is_linux():
        return _linux_battery(power_supply)
    return None


def process_table(run: Run | None = None) -> list[dict[str, Any]] | None:
    try:
        text = _run(run, ["ps", "-A", "-o", "pid=,ppid=,pgid=,stat="])
        if not text.strip():
            return None
        rows: list[dict[str, Any]] = []
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            rows.append(
                {
                    "pid": int(parts[0]),
                    "ppid": int(parts[1]),
                    "pgid": int(parts[2]),
                    "stat": parts[3],
                }
            )
        return rows or None
    except Exception:  # noqa: BLE001 - boundary: never raise
        return None
