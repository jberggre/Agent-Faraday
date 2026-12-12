"""The usage monitor's settings live in Settings, Usage monitor, and are kept in config.yaml."""

from __future__ import annotations

import pytest

from faraday_ops.usage_monitor import monitor
from faraday_ops.workbench.service import WorkbenchError
from faraday_ops.workbench.settings import SettingsService
from faraday_ops.workbench.store import WorkbenchStore


def service(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("offload:\n  enabled: true\n", encoding="utf-8")
    return SettingsService(path, store=WorkbenchStore(tmp_path / "w.db"), revisions_dir=tmp_path / "rev")


def test_every_monitor_setting_has_a_field_in_its_own_section(tmp_path):
    schema = service(tmp_path).schema()
    assert "usage" in {s["id"] for s in schema["sections"]}
    fields = {f["path"] for s in schema["sections"] if s["id"] == "usage" for f in s["fields"]}
    assert fields == {f"usage_monitor.{key}" for key in monitor.DEFAULTS}


def test_a_new_setting_is_checked_and_written(tmp_path):
    item = service(tmp_path)
    ok = item.validate({"usage_monitor": {"use_all_paid_usage": True, "min_minutes_between_checks": 90}})
    assert ok["patch"] == {"usage_monitor.use_all_paid_usage": True, "usage_monitor.min_minutes_between_checks": 90}
    for bad in ({"usage_monitor.low_at_percent": 0}, {"usage_monitor.low_at_percent": 101},
                {"usage_monitor.min_minutes_between_checks": 0}):
        with pytest.raises(WorkbenchError):
            item.validate(bad)
