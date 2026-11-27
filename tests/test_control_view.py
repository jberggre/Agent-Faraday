from __future__ import annotations

import json

from faraday_ops import units
from faraday_ops.control import view


def test_declared_site_summary_does_not_expose_environment_values() -> None:
    spec = units.parse_daemon(
        {
            "name": "site",
            "command": ["node", "server/server.mjs"],
            "cwd": "/srv/site",
            "env": {
                "PUBLIC_URL": "https://example.com",
                "SITE_TOKEN": "do-not-expose",
            },
        }
    )

    summary = view._declared_summary(spec)

    assert summary is not None
    assert summary["cwd"] == "/srv/site"
    assert summary["env_keys"] == ["PUBLIC_URL", "SITE_TOKEN"]
    assert "do-not-expose" not in json.dumps(summary)


def test_automation_summary_carries_schedule_without_secrets() -> None:
    spec = units.parse_daemon(
        {
            "name": "watchdog",
            "command": ["python", "-m", "faraday_ops", "supervise", "--once"],
            "description": "Watch the site and tunnel",
            "cadence": {"tier": "daily_light", "at": "06:30"},
            "env": {"ALERT_TOKEN": "do-not-expose"},
        }
    )

    summary = view._automation_summary(spec)

    assert summary["unit"] == "faraday-watchdog"
    assert summary["cadence"] == "daily_light"
    assert summary["schedule"] == "06:30"
    assert summary["enabled"] is True
    assert "do-not-expose" not in json.dumps(summary)
    assert "command" not in summary


def test_a_cache_hit_is_marked_stale() -> None:
    view._SLOW.clear()
    calls = [0]

    def load() -> dict[str, int]:
        calls[0] += 1
        return {"value": 1}

    first, _at, first_stale = view._slow("test-cache-hit", 60.0, load)
    second, _same_at, second_stale = view._slow("test-cache-hit", 60.0, load)

    assert first == second == {"value": 1}
    assert calls == [1]
    assert first_stale is False
    assert second_stale is True


def test_optional_missing_provider_does_not_degrade_control_status() -> None:
    status = view._status(
        site={
            "unit": {"running": True, "active": "active"},
            "http": {"ok": True},
            "process": {"listening": True},
            "alignment": [],
        },
        network={"tunnel": {"active": True}},
        host={},
        daemon={"state": "running"},
        providers=[
            {
                "name": "hermes",
                "state": "not-installed",
                "optional": True,
            }
        ],
        jobs={},
        runtime=[],
    )

    assert status == {"overall": "live", "reasons": []}


def test_stop_marker_in_the_view_uses_the_configured_data_directory(
    tmp_path, monkeypatch
) -> None:
    from faraday_ops import state_view

    data_dir = tmp_path / "service-data"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data_dir))
    daemon = state_view._daemon_state(
        {"storage": {"sqlite_path": "/var/lib/faraday/knowledge.db"}}
    )

    assert daemon["stop_file"] == str(data_dir / "STOP")
