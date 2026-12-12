from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from faraday_ops import units
from faraday_ops.workbench.automations import CONFIRM_APPLY, AutomationService
from faraday_ops.workbench.errors import WorkbenchError


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


SECRET = "do-not-print-this-value"


def completed(argv: list[str], code: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)


class System:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.fail_start = False

    def __call__(self, argv: list[str]):
        self.calls.append(list(argv))
        if "show" in argv:
            return completed(
                argv,
                stdout=(
                    "UnitFileState=enabled\n"
                    "ActiveState=active\n"
                    "SubState=running\n"
                    "MainPID=0\n"
                    "NextElapseUSecRealtime=Tue 2026-11-25 04:15:00 MST\n"
                    "Result=success\n"
                ),
            )
        if "start" in argv and self.fail_start:
            return completed(argv, 1, "", "unit failed to start")
        return completed(argv)


class Analyze:
    def __init__(
        self,
        *,
        code: int = 0,
        stdout: str = "Next elapse: Wed 2026-11-25 04:15:00 MST\n",
        error: Exception | None = None,
    ):
        self.calls: list[list[str]] = []
        self.code = code
        self.stdout = stdout
        self.error = error

    def __call__(self, argv: list[str]):
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        return completed(
            argv, self.code, self.stdout, "invalid calendar" if self.code else ""
        )


def journal(argv: list[str]):
    return completed(
        argv,
        stdout=(
            json.dumps(
                {
                    "__REALTIME_TIMESTAMP": "1764070000000000",
                    "MESSAGE": [104, 105],
                    "PRIORITY": "6",
                }
            )
            + "\n"
            + json.dumps(
                {
                    "__REALTIME_TIMESTAMP": "1764070060000000",
                    "MESSAGE": "second run",
                    "PRIORITY": "3",
                }
            )
            + "\n"
            + "{not-json}\n"
        ),
    )


def declaration(path: Path) -> list[units.DaemonSpec]:
    specs = units.parse_document(
        {
            "daemons": [
                {
                    "name": "daily-refresh",
                    "command": ["/bin/true"],
                    "description": "Daily refresh",
                    "cadence": {"tier": "daily_light", "at": "02:30"},
                    "env": {"API_TOKEN": SECRET},
                },
                {
                    "name": "ticker",
                    "command": ["/bin/true"],
                    "description": "Ticker",
                    "cadence": {"tier": "cron", "on_calendar": "*-*-* *:00:00"},
                    "env": {"TICKER_TOKEN": SECRET},
                },
                {
                    "name": "always",
                    "command": ["/bin/true"],
                    "cadence": {"tier": "continuous"},
                },
            ]
        }
    )
    units.save(specs, path)
    return specs


@pytest.fixture(autouse=True)
def clear_runtime_cache():
    units._RUNTIME_CACHE.clear()
    yield
    units._RUNTIME_CACHE.clear()


def service(tmp_path: Path, **overrides):
    path = tmp_path / "daemons.json"
    if not path.exists():
        declaration(path)
    system = overrides.pop("runner", None) or System()
    analyze = overrides.pop("analyze_runner", None) or Analyze()
    return (
        AutomationService(
            daemons_path=path,
            unit_dir=tmp_path / "units",
            user_dir=tmp_path / "user-units",
            runner=system,
            analyze_runner=analyze,
            journal_runner=overrides.pop("journal_runner", journal),
            audit_path=tmp_path / "audit.jsonl",
            **overrides,
        ),
        path,
        system,
        analyze,
    )


def test_list_redacts_environment_values_and_merges_runtime(tmp_path: Path):
    automation, _path, _system, _analyze = service(tmp_path)
    payload = automation.list()
    assert [row["name"] for row in payload["rows"]] == [
        "daily-refresh",
        "ticker",
        "always",
    ]
    assert payload["rows"][0]["env_keys"] == ["API_TOKEN"]
    assert payload["rows"][0]["runtime"]["active"] == "active"
    assert payload["rows"][0]["next_run"].startswith("Tue 2026-11-25")
    assert SECRET not in json.dumps(payload)


def test_validate_checks_calendar_without_writing(tmp_path: Path):
    automation, path, _system, analyze = service(tmp_path)
    before = path.read_bytes()
    payload = automation.validate(
        {
            "name": "ticker",
            "description": "Every weekday",
            "enabled": True,
            "cadence": {"tier": "cron", "on_calendar": "Mon..Fri *-*-* 04:15:00"},
        }
    )
    assert path.read_bytes() == before
    assert payload["next_run"].startswith("Wed 2026-11-25")
    assert (
        payload["changes"]["cadence"]["after"]["on_calendar"]
        == "Mon..Fri *-*-* 04:15:00"
    )
    assert analyze.calls[0][-1] == "Mon..Fri *-*-* 04:15:00"


def test_command_and_environment_are_not_editable(tmp_path: Path):
    automation, path, _system, _analyze = service(tmp_path)
    before = path.read_bytes()
    with pytest.raises(WorkbenchError) as error:
        automation.validate({"name": "ticker", "command": ["/bin/sh", "-c", "id"]})
    assert error.value.code == "field_not_editable"
    assert path.read_bytes() == before


def test_invalid_calendar_and_missing_analyzer_are_named_refusals(tmp_path: Path):
    automation, path, _system, _analyze = service(
        tmp_path, analyze_runner=Analyze(code=1)
    )
    before = path.read_bytes()
    with pytest.raises(WorkbenchError) as error:
        automation.validate(
            {
                "name": "ticker",
                "cadence": {"tier": "cron", "on_calendar": "not a calendar"},
            }
        )
    assert error.value.status == 400
    assert error.value.code == "invalid_calendar"
    assert path.read_bytes() == before

    missing, _path, _system, _analyze = service(
        tmp_path / "missing",
        analyze_runner=Analyze(error=FileNotFoundError("systemd-analyze")),
    )
    with pytest.raises(WorkbenchError) as error:
        missing.validate(
            {
                "name": "ticker",
                "cadence": {"tier": "cron", "on_calendar": "*-*-* 04:15:00"},
            }
        )
    assert error.value.status == 503
    assert error.value.code == "calendar_check_unavailable"


def test_preview_apply_is_single_use_and_redacts_secrets(tmp_path: Path):
    automation, path, system, _analyze = service(tmp_path)
    before = path.read_bytes()
    preview = automation.preview(
        {
            "name": "ticker",
            "cadence": {"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"},
        }
    )
    assert path.read_bytes() == before
    assert "Mon *-*-* 04:15:00" in preview["diff"]
    assert SECRET not in preview["diff"]
    assert "<redacted>" in preview["diff"]
    assert preview["confirm"] == CONFIRM_APPLY

    with pytest.raises(WorkbenchError) as error:
        automation.apply({"preview_id": preview["preview_id"], "confirm": "APPLY"})
    assert error.value.status == 403
    assert path.read_bytes() == before

    preview = automation.preview(
        {
            "name": "ticker",
            "cadence": {"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"},
        }
    )
    applied = automation.apply(
        {"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY}
    )
    assert applied["ok"] is True
    assert applied["report"]["written"]
    assert (
        "OnCalendar=Mon *-*-* 04:15:00"
        in (tmp_path / "units" / "faraday-ticker.timer").read_text()
    )
    assert any(
        argv[-1] in ("faraday-ticker.timer", "faraday-ticker.service")
        and argv[-2] in ("start", "restart")
        for argv in system.calls
        if len(argv) >= 2
    )
    audit = (tmp_path / "audit.jsonl").read_text()
    assert "automation.preview" in audit
    assert "automation.apply" in audit
    assert SECRET not in audit

    with pytest.raises(WorkbenchError) as error:
        automation.apply(
            {"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY}
        )
    assert error.value.status == 404


def test_stale_preview_changes_nothing(tmp_path: Path):
    automation, path, _system, _analyze = service(tmp_path)
    preview = automation.preview(
        {
            "name": "ticker",
            "cadence": {"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"},
        }
    )
    path.write_text(path.read_text() + "\n", encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(WorkbenchError) as error:
        automation.apply(
            {"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY}
        )
    assert error.value.status == 409
    assert error.value.code == "declaration_changed"
    assert path.read_bytes() == before


def test_expired_preview_changes_nothing(tmp_path: Path):
    clock = [10.0]
    automation, path, _system, _analyze = service(
        tmp_path, ttl_s=10, clock=lambda: clock[0]
    )
    preview = automation.preview(
        {
            "name": "ticker",
            "cadence": {"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"},
        }
    )
    before = path.read_bytes()
    clock[0] = 25.0
    with pytest.raises(WorkbenchError) as error:
        automation.apply(
            {"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY}
        )
    assert error.value.status == 410
    assert path.read_bytes() == before


def test_run_now_and_history_redact_declared_environment_values(tmp_path: Path):
    class SecretSystem(System):
        def __call__(self, argv: list[str]):
            if "start" in argv:
                self.calls.append(list(argv))
                return completed(argv, 1, f"job failed with {SECRET}")
            return super().__call__(argv)

    def secret_journal(argv: list[str]):
        return completed(
            argv,
            stdout=json.dumps(
                {"__REALTIME_TIMESTAMP": "1764070000000000", "MESSAGE": f"printed {SECRET}"}
            )
            + "\n",
        )
    automation, _path, _system, _analyze = service(
        tmp_path, runner=SecretSystem(), journal_runner=secret_journal
    )
    run = automation.run_now("ticker")
    assert run["success"] is False
    assert SECRET not in run["output"]
    assert "<redacted>" in run["output"]
    history = automation.history("ticker")
    assert SECRET not in history["entries"][0]["message"]
    assert "<redacted>" in history["entries"][0]["message"]


def test_run_now_uses_the_declared_unit_only(tmp_path: Path):
    automation, _path, system, _analyze = service(tmp_path)
    system.calls.clear()
    result = automation.run_now("ticker")
    assert result["success"] is True
    assert [argv for argv in system.calls if "start" in argv] == [
        ["systemctl", "--user", "start", "faraday-ticker.service"]
    ]
    with pytest.raises(WorkbenchError) as error:
        automation.run_now("always")
    assert error.value.code == "not_scheduled"

    specs = units.load(tmp_path / "daemons.json")
    disabled = [
        units.parse_daemon({**spec.as_dict(), "enabled": False})
        if spec.name == "ticker"
        else spec
        for spec in specs
    ]
    units.save(disabled, tmp_path / "daemons.json")
    with pytest.raises(WorkbenchError) as error:
        automation.run_now("ticker")
    assert error.value.code == "automation_disabled"


def test_history_is_read_only_and_reports_malformed_rows(tmp_path: Path):
    automation, _path, _system, _analyze = service(tmp_path)
    payload = automation.history("ticker", 5)
    assert payload["available"] is True
    assert [entry["message"] for entry in payload["entries"]] == ["hi", "second run"]
    assert payload["entries"][0]["at"].startswith("2025-11-25T")
    assert payload["malformed"] == 1

    unavailable, _path, _system, _analyze = service(
        tmp_path / "journal-fail",
        journal_runner=lambda argv: completed(argv, 1, "", "No journal files"),
    )
    payload = unavailable.history("ticker")
    assert payload["available"] is False
    assert "No journal files" in payload["detail"]


def test_apply_restarts_only_the_edited_job(tmp_path: Path):
    automation, path, system, _analyze = service(tmp_path)
    preview = automation.preview(
        {
            "name": "ticker",
            "cadence": {"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"},
        }
    )
    system.calls.clear()
    automation.apply({"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY})
    acted = [
        argv[-1]
        for argv in system.calls
        if len(argv) >= 2 and argv[-2] in ("start", "restart", "enable", "disable")
    ]
    assert acted
    assert all(u.startswith("faraday-ticker") for u in acted)
    # The other daemons must NOT be touched — only the edited job's units get
    # restarted/enabled/disabled.
    for unit in acted:
        assert "daily-refresh" not in unit, f"unexpected unit {unit}"
        assert "always" not in unit, f"unexpected unit {unit}"


def test_the_apps_own_service_cannot_be_edited_here(tmp_path: Path):
    # Build a declaration that includes a daemon named 'control' (continuous)
    specs = units.load(tmp_path / "daemons.json")
    control_spec = units.parse_daemon(
        {
            "name": "control",
            "command": ["/bin/true"],
            "cadence": {"tier": "continuous"},
        }
    )
    specs.append(control_spec)
    units.save(specs, tmp_path / "daemons.json")

    automation, _path, _system, _analyze = service(tmp_path)
    with pytest.raises(WorkbenchError) as exc_info:
        automation.preview({"name": "control", "description": "x"})
    assert "terminal" in str(exc_info.value).lower()

    # Same guard for 'site'
    site_spec = units.parse_daemon(
        {
            "name": "site",
            "command": ["/bin/true"],
            "cadence": {"tier": "continuous"},
        }
    )
    specs.append(site_spec)
    units.save(specs, tmp_path / "daemons.json")

    automation2, _path2, _system2, _analyze2 = service(tmp_path)
    with pytest.raises(WorkbenchError) as exc_info:
        automation2.preview({"name": "site", "description": "x"})
    assert "terminal" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Model field tests (plan J2)
# ---------------------------------------------------------------------------

def _make_cfg_with_models(tmp_path: Path) -> dict:
    """Build a minimal cfg that has catalogue models so model validation works."""
    return {
        "workbench": {"runtime": {"model": "gpt-4o"}},
        "seats": {
            "seats": {"default": {"chat": ["chat:openai"]}},
            "chat_providers": {
                "openai": {
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key_env": "OPENAI_API_KEY",
                }
            },
        },
    }


def test_invalid_model_is_refused_with_400(tmp_path: Path):
    cfg = _make_cfg_with_models(tmp_path)
    automation, _path, _system, _analyze = service(tmp_path, cfg=cfg)
    with pytest.raises(WorkbenchError) as exc_info:
        automation.validate(
            {"name": "ticker", "model": "nonexistent-model"}
        )
    assert exc_info.value.status == 400
    assert exc_info.value.code == "invalid_model"
    assert "nonexistent-model" in str(exc_info.value)


def test_catalogue_model_is_accepted_and_appears_in_preview(tmp_path: Path):
    cfg = _make_cfg_with_models(tmp_path)
    automation, _path, _system, _analyze = service(tmp_path, cfg=cfg)
    preview = automation.validate(
        {"name": "ticker", "model": "gpt-4o"}
    )
    assert preview["automation"]["model"] == "gpt-4o"
    assert "model" in preview["changes"]
    assert preview["changes"]["model"]["after"] == "gpt-4o"


def test_clearing_model_with_empty_string_works(tmp_path: Path):
    cfg = _make_cfg_with_models(tmp_path)
    automation, path, system, _analyze = service(tmp_path, cfg=cfg)
    # First set a model via preview + apply
    preview = automation.preview(
        {"name": "ticker", "model": "gpt-4o"}
    )
    automation.apply({"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY})
    # Now clear it with empty string
    preview2 = automation.preview(
        {"name": "ticker", "model": ""}
    )
    assert "model" in preview2["changes"]
    assert preview2["changes"]["model"]["after"] == ""
    automation.apply({"preview_id": preview2["preview_id"], "confirm": CONFIRM_APPLY})
    # Verify the row shows empty model
    rows = automation.list()["rows"]
    ticker_row = next(r for r in rows if r["name"] == "ticker")
    assert ticker_row.get("model") == ""


def test_model_with_newline_is_refused(tmp_path: Path):
    cfg = _make_cfg_with_models(tmp_path)
    automation, _path, _system, _analyze = service(tmp_path, cfg=cfg)
    with pytest.raises(WorkbenchError) as exc_info:
        automation.validate(
            {"name": "ticker", "model": "gpt-4o\nbad"}
        )
    assert exc_info.value.status == 400
    assert exc_info.value.code == "invalid_model"


def test_protected_automation_refuses_model_change(tmp_path: Path):
    # Build a declaration that includes 'control' (protected)
    specs = units.load(tmp_path / "daemons.json")
    control_spec = units.parse_daemon(
        {
            "name": "control",
            "command": ["/bin/true"],
            "cadence": {"tier": "continuous"},
        }
    )
    specs.append(control_spec)
    units.save(specs, tmp_path / "daemons.json")

    cfg = _make_cfg_with_models(tmp_path)
    automation, _path, _system, _analyze = service(tmp_path, cfg=cfg)
    with pytest.raises(WorkbenchError) as exc_info:
        automation.preview({"name": "control", "model": "gpt-4o"})
    assert "terminal" in str(exc_info.value).lower()


def test_the_preview_shows_the_model_but_still_hides_other_environment_values(tmp_path: Path):
    cfg = _make_cfg_with_models(tmp_path)
    automation, _path, _system, _analyze = service(tmp_path, cfg=cfg)
    preview = automation.preview({"name": "ticker", "model": "gpt-4o"})
    assert "Environment=FARADAY_MODEL=gpt-4o" in preview["diff"]
    assert SECRET not in preview["diff"]
