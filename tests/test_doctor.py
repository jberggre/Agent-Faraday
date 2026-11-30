"""`faraday doctor`: required checks decide the exit code, optional ones only warn."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout

from faraday_ops import cli, doctor


def _probes(**overrides):
    base = {name: (lambda: (True, "ok")) for name in doctor.PROBES}
    base.update(overrides)
    return base


def test_required_check_failure_makes_ok_false() -> None:
    report = doctor.run_doctor({}, probes=_probes(python=lambda: (False, "3.10")))
    assert report["ok"] is False
    assert next(c for c in report["checks"] if c["name"] == "python") == {
        "name": "python", "ok": False, "required": True, "detail": "3.10", "fix": doctor.FIXES["python"],
    }


def test_every_probe_names_a_fix_when_failing() -> None:
    report = doctor.run_doctor({}, probes={name: (lambda: (False, "missing")) for name in doctor.PROBES})
    for check in report["checks"]:
        assert check["ok"] is False
        assert isinstance(check.get("fix"), str) and len(check["fix"]) > 10


def test_an_optional_failure_is_a_warning_and_ok_stays_true() -> None:
    report = doctor.run_doctor({}, probes=_probes(ollama=lambda: (False, "unreachable")))
    assert report["ok"] is True
    check = next(c for c in report["checks"] if c["name"] == "ollama")
    assert check["ok"] is False and check["required"] is False


def test_a_probe_that_raises_is_a_failed_check_not_a_traceback() -> None:
    def boom():
        raise OSError("disk gone")

    report = doctor.run_doctor({}, probes=_probes(data_dir=boom))
    check = next(c for c in report["checks"] if c["name"] == "data_dir")
    assert check["ok"] is False and "disk gone" in check["detail"]


def test_missing_ollama_and_sandbox_exit_zero_with_warnings() -> None:
    report = doctor.run_doctor({}, probes=_probes(ollama=lambda: (False, "down"), sandbox=lambda: (False, "no bwrap")))
    assert report["ok"] is True and sum(1 for c in report["checks"] if not c["ok"]) == 2


def test_plugin_load_failures_are_listed_as_a_warning(monkeypatch) -> None:
    from faraday_ops import plugin_api

    monkeypatch.setattr(
        plugin_api, "load_plugins",
        lambda cfg, entry_points=None: plugin_api.Registry(report=[{"name": "bad", "ok": False, "error": "ImportError: x"}]),
    )
    ok, detail = doctor.check_plugins({})
    assert ok is False and "bad" in detail


def test_cli_doctor_prints_json_and_exits_by_ok(monkeypatch) -> None:
    monkeypatch.setattr(doctor, "PROBE_FUNCS", {**doctor.PROBE_FUNCS, "python": lambda cfg: (False, "old")})
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["doctor"])
    assert code == 1 and json.loads(out.getvalue())["ok"] is False


def test_doctor_reports_a_missing_config_instead_of_dying_before_it_runs(tmp_path) -> None:
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["--config", str(tmp_path / "nope.yaml"), "doctor"])
    report = json.loads(out.getvalue())
    config = next(c for c in report["checks"] if c["name"] == "config")
    assert code == 1 and config["ok"] is False and "nope.yaml" in config["detail"]


def test_the_config_check_really_loads_the_config(tmp_path) -> None:
    good = tmp_path / "c.yaml"
    good.write_text("system: {a: 1}\n")
    ok, detail = doctor.check_config({"_source_path": str(good)})
    assert ok is True
    bad = tmp_path / "bad.yaml"
    bad.write_text("- just\n- a list\n")
    ok, detail = doctor.check_config({"_source_path": str(bad)})
    assert ok is False and "mapping" in detail


def test_the_models_check_warns_when_no_local_worker_fits_and_never_fails_the_doctor(monkeypatch) -> None:
    from faraday_ops import hardware

    tiny = hardware.Hardware("Linux", "x86_64", "cpu", 2, 2048, 500, (), "missing")
    monkeypatch.setattr(hardware, "detect", lambda env=None: tiny)
    ok, detail = doctor.check_models({})
    assert ok is False and "hosted" in detail
    report = doctor.run_doctor({}, probes=_probes(models=lambda: (False, detail)))
    assert report["ok"] is True  # optional, so a warning only
    machine = hardware.Hardware("Linux", "x86_64", "cpu", 8, 32768, 500, (hardware.Gpu("nvidia", "X", 16376, "discrete"),), "running")
    monkeypatch.setattr(hardware, "detect", lambda env=None: machine)
    ok, detail = doctor.check_models({})
    assert ok is True and "qwen3.6:35b-a3b" in detail
