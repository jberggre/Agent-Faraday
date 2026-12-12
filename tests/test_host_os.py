from __future__ import annotations

import subprocess
from pathlib import Path

from faraday_ops import host_os
from faraday_ops.control import hostinfo


def test_platform_checks(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    assert host_os.is_macos() is True
    assert host_os.is_linux() is False
    assert host_os.is_windows() is False

    monkeypatch.setattr(host_os.sys, "platform", "linux")
    assert host_os.is_linux() is True
    assert host_os.is_macos() is False

    monkeypatch.setattr(host_os.sys, "platform", "win32")
    assert host_os.is_windows() is True
    assert host_os.is_macos() is False


def test_macos_cpu_load(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")

    def fake_run(argv):
        if argv == ["sysctl", "-n", "vm.loadavg"]:
            return "{ 1.52 1.31 1.20 }"
        if argv == ["sysctl", "-n", "hw.ncpu"]:
            return "8"
        return ""

    assert host_os.cpu_load(run=fake_run) == {
        "load1": 1.52,
        "load5": 1.31,
        "load15": 1.2,
        "cpus": 8,
    }


def test_macos_memory(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    vm_stat = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                             200000.
Pages inactive:                           50000.
Pages speculative:                         2000.
Pages throttled:                              0.
Pages wired down:                         90000.
"""

    def fake_run(argv):
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return "17179869184"
        if argv == ["vm_stat"]:
            return vm_stat
        return ""

    data = host_os.memory(run=fake_run)
    assert data["total_mb"] == 16384.0
    # free pages = 10000 + 50000 + 2000 = 62000
    # used_pct = round((1 - (62000*16384/17179869184))*100,1)
    assert data["used_pct"] == round((1 - (62000 * 16384 / 17179869184)) * 100, 1)


def test_macos_uptime(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")

    def fake_run(argv):
        if argv == ["sysctl", "-n", "kern.boottime"]:
            return "{ sec = 1000, usec = 0 } Sat Jan  1 00:16:40 2000"
        return ""

    assert host_os.uptime_s(run=fake_run, now=4600) == 3600.0


def test_macos_battery(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    pmset = """Now drawing from 'AC Power'
 -InternalBattery-0 (id=1234567)	85%; charging; 0:45 remaining present: true"""
    ioreg = """
+-o AppleSmartBattery  <class AppleSmartBattery, id 0x100000123, registered, matched, active, busy 0 (0 ms), retain 7>
    {
      "CycleCount" = 412
      "MaxCapacity" = 4380
      "DesignCapacity" = 5103
    }
"""

    def fake_run(argv):
        if argv == ["pmset", "-g", "batt"]:
            return pmset
        if argv == ["ioreg", "-rc", "AppleSmartBattery"]:
            return ioreg
        return ""

    assert host_os.battery(run=fake_run) == {
        "percent": 85,
        "charging": True,
        "on_ac": True,
        "cycle_count": 412,
        "health_pct": 86,
    }


def test_macos_battery_uses_raw_max_capacity(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    pmset = "Now drawing from 'Battery Power'\n -InternalBattery-0\t70%; discharging; present: true"
    ioreg = """
    {
      "CycleCount" = 10
      "AppleRawMaxCapacity" = 4500
      "MaxCapacity" = 4000
      "DesignCapacity" = 5000
    }
"""

    def fake_run(argv):
        if argv == ["pmset", "-g", "batt"]:
            return pmset
        if argv == ["ioreg", "-rc", "AppleSmartBattery"]:
            return ioreg
        return ""

    data = host_os.battery(run=fake_run)
    assert data["percent"] == 70
    assert data["charging"] is False
    assert data["on_ac"] is False
    assert data["health_pct"] == 90


def test_no_battery_is_none(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")

    def fake_run(argv):
        if argv == ["pmset", "-g", "batt"]:
            return "Now drawing from 'AC Power'\n"
        return ""

    assert host_os.battery(run=fake_run) is None


def test_linux_battery(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "linux")
    bat0 = tmp_path / "BAT0"
    bat0.mkdir()
    (bat0 / "capacity").write_text("73\n", encoding="utf-8")
    (bat0 / "status").write_text("Discharging\n", encoding="utf-8")
    (bat0 / "cycle_count").write_text("120\n", encoding="utf-8")
    (bat0 / "energy_full").write_text("4000\n", encoding="utf-8")
    (bat0 / "energy_full_design").write_text("5000\n", encoding="utf-8")

    assert host_os.battery(run=lambda argv: "", power_supply=tmp_path) == {
        "percent": 73,
        "charging": False,
        "on_ac": False,
        "cycle_count": 120,
        "health_pct": 80,
    }

    # charge_full fallback
    bat1 = tmp_path / "BAT1"
    bat1.mkdir()
    (bat1 / "capacity").write_text("50\n", encoding="utf-8")
    (bat1 / "status").write_text("Charging\n", encoding="utf-8")
    (bat1 / "cycle_count").write_text("1\n", encoding="utf-8")
    (bat1 / "charge_full").write_text("3000\n", encoding="utf-8")
    (bat1 / "charge_full_design").write_text("6000\n", encoding="utf-8")
    # remove BAT0 so BAT1 would be used? easier use separate dir
    only = tmp_path / "only"
    only.mkdir()
    b = only / "BAT1"
    b.mkdir()
    (b / "capacity").write_text("50\n", encoding="utf-8")
    (b / "status").write_text("Charging\n", encoding="utf-8")
    (b / "charge_full").write_text("3000\n", encoding="utf-8")
    (b / "charge_full_design").write_text("6000\n", encoding="utf-8")
    data = host_os.battery(run=lambda argv: "", power_supply=only)
    assert data["percent"] == 50
    assert data["charging"] is True
    assert data["on_ac"] is True
    assert data["health_pct"] == 50


def test_linux_no_battery_is_none(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "linux")
    assert host_os.battery(run=lambda argv: "", power_supply=tmp_path) is None


def test_failed_command_is_none(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")

    def fake_run(argv):
        return ""

    assert host_os.cpu_load(run=fake_run) is None
    assert host_os.memory(run=fake_run) is None
    assert host_os.uptime_s(run=fake_run, now=100) is None
    assert host_os.battery(run=fake_run) is None
    assert host_os.process_table(run=fake_run) is None


def test_macos_process_table(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    ps = """  1     0     1 Ss
  123   1   123 S
  456 123   123 R+
"""

    def fake_run(argv):
        if argv == ["ps", "-A", "-o", "pid=,ppid=,pgid=,stat="]:
            return ps
        return ""

    assert host_os.process_table(run=fake_run) == [
        {"pid": 1, "ppid": 0, "pgid": 1, "stat": "Ss"},
        {"pid": 123, "ppid": 1, "pgid": 123, "stat": "S"},
        {"pid": 456, "ppid": 123, "pgid": 123, "stat": "R+"},
    ]


def test_hostinfo_uses_host_os_on_macos(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")

    def fake_run(argv):
        mapping = {
            ("sysctl", "-n", "hw.memsize"): "17179869184",
            ("vm_stat",): """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages inactive:                           50000.
Pages speculative:                         2000.
""",
            ("sysctl", "-n", "vm.loadavg"): "{ 1.52 1.31 1.20 }",
            ("sysctl", "-n", "hw.ncpu"): "8",
            ("sysctl", "-n", "kern.boottime"): "{ sec = 1000, usec = 0 }",
            ("pmset", "-g", "batt"): "Now drawing from 'AC Power'\n -InternalBattery-0\t85%; charging; present: true",
            ("ioreg", "-rc", "AppleSmartBattery"): '"CycleCount" = 412\n"MaxCapacity" = 4380\n"DesignCapacity" = 5103\n',
        }
        return mapping.get(tuple(argv), "")

    monkeypatch.setattr(host_os, "default_run", fake_run)

    mem = hostinfo.memory()
    assert mem["total_mb"] == 16384.0

    data = hostinfo.read()
    assert "battery" in data
    assert data["battery"]["percent"] == 85


def test_ac_attached_not_charging_is_not_charging(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    pmset_text = (
        "Now drawing from 'AC Power'\n"
        " -InternalBattery-0 (id=1)\t80%; AC attached; not charging present: true"
    )
    result = host_os._parse_pmset(pmset_text)
    assert result is not None
    assert result["charging"] is False


def test_battery_health_prefers_raw_capacity(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    ioreg_text = (
        '"AppleRawMaxCapacity" = 4000\n'
        '"MaxCapacity" = 100\n'
        '"DesignCapacity" = 5103\n'
    )
    result = host_os._parse_ioreg(ioreg_text)
    assert result["health_pct"] == round(4000 / 5103 * 100)


def test_battery_health_treats_small_max_capacity_as_percent(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    ioreg_text = (
        '"MaxCapacity" = 87\n'
        '"DesignCapacity" = 5103\n'
    )
    result = host_os._parse_ioreg(ioreg_text)
    assert result["health_pct"] == 87


def test_mac_memory_reads_swap_or_leaves_it_out(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")

    def fake_run(argv):
        if argv == ["sysctl", "-n", "vm.swapusage"]:
            return "total = 2048.00M  used = 512.50M  free = 1535.50M  (encrypted)"
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return "17179869184"
        if argv == ["vm_stat"]:
            return """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                             200000.
Pages inactive:                           50000.
Pages speculative:                         2000.
"""
        return ""

    data = host_os.memory(run=fake_run)
    assert data is not None
    assert data["swap_total_mb"] == 2048.0
    assert data["swap_used_mb"] == 512.5

    def fake_run_fail(argv):
        if argv == ["sysctl", "-n", "vm.swapusage"]:
            raise subprocess.TimeoutExpired("sysctl", 5)
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return "17179869184"
        if argv == ["vm_stat"]:
            return """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                             200000.
Pages inactive:                           50000.
Pages speculative:                         2000.
"""
        return ""

    data2 = host_os.memory(run=fake_run_fail)
    assert data2 is not None
    assert "swap_total_mb" not in data2
    assert "swap_used_mb" not in data2


def test_alive_when_ps_fails_on_macos(monkeypatch):
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    from faraday_ops.workbench import procs

    def fake_kill(pid, sig):
        pass  # succeeds

    def fake_process_table():
        raise subprocess.TimeoutExpired("ps", 5)

    monkeypatch.setattr("os.kill", fake_kill)
    monkeypatch.setattr(host_os, "process_table", fake_process_table)

    result = procs._alive(12345)
    assert result is True


def test_alive_when_the_real_ps_command_fails_on_macos(monkeypatch):
    """process_table() swallows a ps failure and returns None; _alive must still say alive."""
    monkeypatch.setattr(host_os.sys, "platform", "darwin")
    from faraday_ops.workbench import procs

    def timing_out_run(argv):
        raise subprocess.TimeoutExpired(argv, 5)

    monkeypatch.setattr("os.kill", lambda pid, sig: None)
    monkeypatch.setattr(host_os, "default_run", timing_out_run)

    assert host_os.process_table() is None
    assert procs._alive(12345) is True
