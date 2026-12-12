"""Sensors: discovery, and the difference between "cool" and "blind"."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from faraday_ops import sensors


def hwmon(tmp_path: Path, name: str, readings: dict[str, tuple[str, int]]) -> Path:
    """Build a fake /sys/class/hwmon/hwmonN tree."""
    directory = tmp_path / "hwmon0"
    directory.mkdir(parents=True)
    (directory / "name").write_text(name + "\n", encoding="utf-8")
    for sensor, (label, millidegrees) in readings.items():
        (directory / f"{sensor}_label").write_text(label + "\n", encoding="utf-8")
        (directory / f"{sensor}_input").write_text(f"{millidegrees}\n", encoding="utf-8")
    return tmp_path


def test_cpu_temperature_prefers_the_package_sensor(tmp_path: Path):
    root = hwmon(
        tmp_path,
        "coretemp",
        {
            "temp1": ("Package id 0", 45_500),
            "temp2": ("Core 0", 61_000),
        },
    )
    reading = sensors.cpu_temp_c(root)
    assert reading.measured is True
    assert reading.value == 45.5
    assert reading.source.startswith("coretemp")


def test_missing_hwmon_is_unmeasured_not_zero(tmp_path: Path):
    reading = sensors.cpu_temp_c(tmp_path / "absent")
    assert reading.measured is False
    assert reading.value is None
    assert "hwmon" in reading.detail


def test_unknown_driver_is_reported(tmp_path: Path):
    root = hwmon(tmp_path, "acpitz", {"temp1": ("", 30_000)})
    reading = sensors.cpu_temp_c(root)
    assert reading.measured is False
    assert "sensors-detect" in reading.detail


def test_missing_nvidia_smi_is_unmeasured(monkeypatch):
    monkeypatch.setattr(sensors.shutil, "which", lambda _name: None)
    reading = sensors.gpu_temp_c()
    assert reading.measured is False
    assert reading.value is None


def test_unparseable_nvidia_output_is_unmeasured(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sensors.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")

    class Result:
        returncode = 0
        stdout = "[N/A]\n"
        stderr = ""

    monkeypatch.setattr(sensors.subprocess, "run", lambda *a, **k: Result())
    reading = sensors.gpu_temp_c()
    assert reading.measured is False
    assert "unparseable" in reading.detail


def test_disk_usage_measures_a_real_volume(tmp_path: Path):
    reading = sensors.disk_used_pct(tmp_path)
    assert reading.measured is True
    assert reading.value is not None and 0.0 <= reading.value <= 100.0
    assert sensors.disk_used_pct(tmp_path / "absent").measured is False


def test_lock_wait_on_a_missing_database_is_unmeasured(tmp_path: Path):
    reading = sensors.sqlite_lock_wait_ms(tmp_path / "absent.db")
    assert reading.measured is False
    assert "does not exist" in reading.detail


def test_lock_wait_measures_an_uncontended_write(tmp_path: Path):
    db = tmp_path / "knowledge.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t (a INTEGER)")
    reading = sensors.sqlite_lock_wait_ms(db)
    assert reading.measured is True
    assert (reading.value or 0) >= 0.0


def test_lock_wait_reports_contention(tmp_path: Path):
    db = tmp_path / "knowledge.db"
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("CREATE TABLE t (a INTEGER)")
    holder.execute("BEGIN IMMEDIATE")
    try:
        reading = sensors.sqlite_lock_wait_ms(db, timeout_ms=100)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert reading.measured is True
    assert "locked" in reading.detail


def test_snapshot_marks_unmeasured_readings(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sensors.shutil, "which", lambda _name: None)
    payload = sensors.snapshot(db_path=tmp_path / "knowledge.db", disk_path=tmp_path, hwmon=tmp_path / "abs")
    assert payload["all_measured"] is False
    by_name = {reading["name"]: reading for reading in payload["readings"]}
    assert by_name["gpu_temp_c"]["measured"] is False
    assert by_name["disk_used_pct"]["measured"] is True
