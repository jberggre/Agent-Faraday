from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import units


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    # These tests feed systemctl output; on a Mac units.runtime would read launchctl instead.
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


def _runner(stdout: str):
    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    return run


def test_runtime_reports_systemd_state_and_pid() -> None:
    spec = units.parse_daemon(
        {"name": "site", "command": ["node", "server.mjs"], "cwd": "/srv/site"}
    )
    stdout = (
        "ActiveState=active\nSubState=running\nMainPID=123\n"
        "ActiveEnterTimestamp=Mon 2026-11-24 10:00:00 MST\n"
        "UnitFileState=enabled\nNextElapseUSecRealtime=\nResult=success\n"
    )
    rows = units.runtime(
        [spec],
        runner=_runner(stdout),
        systemctl=("systemctl", "--user"),
        cache_s=0,
    )
    assert rows[0]["active"] == "active"
    assert rows[0]["pid"] == 123
    assert rows[0]["installed"] is True
    assert rows[0]["service_result"] == "success"


def _site_cfg(cwd: Path) -> dict:
    return {
        "operator": {
            "site": {
                "command": ["/bin/true"],
                "cwd": str(cwd),
                "url": "http://127.0.0.1:8123/",
            }
        },
        "storefront": {"public_url": "https://example.com"},
    }


def test_sync_site_rejects_a_missing_cwd(tmp_path: Path) -> None:
    with pytest.raises(units.UnitError, match="not a directory"):
        units.sync_site(
            _site_cfg(tmp_path / "missing-storefront"),
            dry_run=True,
            daemons_path=tmp_path / "daemons.json",
        )


def test_sync_site_replaces_a_broken_old_template(tmp_path: Path) -> None:
    old = units.parse_daemon(
        {
            "name": "site",
            "command": ["/bin/true"],
            "cwd": str(tmp_path),
            "template_dir": str(tmp_path / "missing-template"),
        }
    )
    path = tmp_path / "daemons.json"
    units.save([old], path)

    result = units.sync_site(_site_cfg(tmp_path), dry_run=True, daemons_path=path)

    assert result["ok"] is True
    assert result["changed"] is True
    assert result["declaration"]["template_dir"] == ""
    assert f"WorkingDirectory={tmp_path}" in result["service"]
