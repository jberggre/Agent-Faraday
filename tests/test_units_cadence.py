from __future__ import annotations

import argparse
import json
import subprocess

import pytest

from faraday_ops import units


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


def _spec(cadence: dict) -> units.DaemonSpec:
    return units.parse_daemon(
        {
            "name": "scheduled",
            "command": ["/bin/true"],
            "cadence": cadence,
        }
    )


def test_cron_renders_on_calendar_and_a_one_shot_service() -> None:
    spec = _spec({"tier": "cron", "on_calendar": "Mon..Fri *-*-* 09:00:00"})
    assert spec.cadence.on_calendar == "Mon..Fri *-*-* 09:00:00"
    assert spec.cadence.as_dict()["on_calendar"] == "Mon..Fri *-*-* 09:00:00"
    assert "Type=oneshot" in units.render_service(spec)
    timer = units.render_timer(spec)
    assert "OnCalendar=Mon..Fri *-*-* 09:00:00" in timer
    assert "Persistent=true" in timer


def test_cron_requires_an_on_calendar_expression() -> None:
    with pytest.raises(units.UnitError, match="on_calendar is required"):
        _spec({"tier": "cron", "on_calendar": "  "})


def test_cron_refuses_multiline_calendars() -> None:
    with pytest.raises(units.UnitError, match="single line"):
        _spec({"tier": "cron", "on_calendar": "*-*-* 09:00:00\nInjected=1"})


def test_legacy_daily_cadence_keeps_its_rendered_calendar_and_shape() -> None:
    spec = _spec({"tier": "daily_light", "at": "02:30"})
    assert "on_calendar" not in spec.cadence.as_dict()
    assert "OnCalendar=*-*-* 2:30:00" in units.render_timer(spec)


def test_on_demand_installs_the_service_without_a_timer() -> None:
    spec = _spec({"tier": "on_demand"})
    assert set(units.units_for(spec)) == {"faraday-scheduled.service"}


def test_nightshift_is_a_disabled_daily_no_commit_pass() -> None:
    spec = units.parse_daemon(units.DEFAULT_NIGHTSHIFT)
    assert spec.name == "nightshift"
    assert spec.enabled is False
    assert spec.cadence.tier == "daily_light"
    assert "--no-commit" in spec.command
    assert "OnCalendar=*-*-* 2:30:00" in units.render_timer(spec)


def test_ensure_adds_once_without_replacing_the_owner_declaration() -> None:
    owner = units.parse_daemon(
        {"name": "nightshift", "command": ["/bin/true"], "enabled": False}
    )
    assert units.ensure([owner], units.parse_daemon(units.DEFAULT_NIGHTSHIFT)) == [owner]
    added = units.ensure([], units.parse_daemon(units.DEFAULT_NIGHTSHIFT))
    assert [spec.name for spec in added] == ["nightshift"]


def test_set_enabled_changes_only_the_switch() -> None:
    spec = units.parse_daemon(units.DEFAULT_NIGHTSHIFT)
    enabled = units.set_enabled([spec], "nightshift", True)
    assert enabled[0].enabled is True
    assert enabled[0].command == spec.command
    assert enabled[0].cadence == spec.cadence


def test_stop_asks_for_the_timer_and_the_service() -> None:
    spec = units.parse_daemon(units.DEFAULT_NIGHTSHIFT)
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        if "show" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="LoadState=loaded\nUnitFileState=enabled\nActiveState=active\n",
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    result = units.stop(spec, runner=runner, systemctl=("systemctl", "--user"))
    assert result["ok"] is True
    assert [call for call in seen if "stop" in call] == [
        ["systemctl", "--user", "stop", "faraday-nightshift.timer"],
        ["systemctl", "--user", "stop", "faraday-nightshift.service"],
    ]


def test_stop_is_not_a_failure_for_a_unit_never_installed() -> None:
    """`off` on the documented default state (declared, not installed) is clean."""
    spec = units.parse_daemon(units.DEFAULT_NIGHTSHIFT)
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="LoadState=not-found\n", stderr="")

    result = units.stop(spec, runner=runner, systemctl=("systemctl", "--user"))
    assert result["ok"] is True
    assert not any("stop" in call for call in seen)


def test_apply_only_leaves_other_declared_units_alone(tmp_path) -> None:
    night = units.set_enabled([units.parse_daemon(units.DEFAULT_NIGHTSHIFT)], "nightshift", True)[0]
    worker = units.parse_daemon(
        {"name": "worker", "command": ["/bin/true"], "cadence": {"tier": "continuous"}}
    )
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if "show" in argv:
            return subprocess.CompletedProcess(
                argv, 0, stdout="UnitFileState=enabled\nActiveState=inactive\n", stderr=""
            )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    units.apply(
        [night, worker],
        unit_dir=tmp_path / "units",
        user_dir=tmp_path / "user",
        reconcile=True,
        only={"nightshift"},
        runner=runner,
    )

    assert any(call[-1] == "faraday-nightshift.timer" and "start" in call for call in calls)
    assert not any("faraday-worker" in " ".join(call) for call in calls)


def test_nightshift_off_reports_a_stop_failure(monkeypatch, tmp_path, capsys) -> None:
    from faraday_ops import cli

    night = units.parse_daemon(units.DEFAULT_NIGHTSHIFT)
    monkeypatch.setattr(units, "load", lambda: [night])
    monkeypatch.setattr(units, "save", lambda specs: tmp_path / "daemons.json")
    monkeypatch.setattr(units, "stop", lambda spec, **kwargs: {"ok": False, "units": []})

    class Report:
        failed = ()

        def as_dict(self):
            return {"failed": []}

    monkeypatch.setattr(units, "apply", lambda *a, **k: Report())
    code = cli.cmd_nightshift(
        {}, argparse.Namespace(action="off", follow=False, lines=80)
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["ok"] is False
    assert "did not stop" in payload["reason"]


def test_nightshift_status_names_a_broken_declaration(monkeypatch, capsys) -> None:
    from faraday_ops import cli

    def broken():
        raise units.UnitError("bad daemons.json")

    monkeypatch.setattr(units, "load", broken)
    code = cli.cmd_nightshift(
        {}, argparse.Namespace(action="status", follow=False, lines=80)
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["ok"] is False
    assert "bad daemons.json" in payload["reason"]
