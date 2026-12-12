from __future__ import annotations

import pytest

from faraday_ops import units


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


@pytest.mark.parametrize("bad", [chr(10), chr(13), chr(0), chr(127), chr(27)])
def test_a_description_with_a_line_break_is_refused(bad: str) -> None:
    payload = {
        "name": "daily-refresh",
        "command": ["/bin/true"],
        "description": "x" + bad + "[Service]" + bad + "ExecStartPre=/bin/touch /tmp/pwn",
    }
    with pytest.raises(units.UnitError):
        units.parse_daemon(payload)


@pytest.mark.parametrize("key", ["cwd", "template_dir"])
def test_other_text_fields_refuse_control_characters(key: str) -> None:
    payload = {
        "name": "daily-refresh",
        "command": ["/bin/true"],
        key: "a" + chr(10) + "b",
    }
    with pytest.raises(units.UnitError):
        units.parse_daemon(payload)


def test_a_plain_description_still_works() -> None:
    payload = {
        "name": "daily-refresh",
        "command": ["/bin/true"],
        "description": "Refresh the docs every day",
    }
    spec = units.parse_daemon(payload)
    assert spec.description == "Refresh the docs every day"


# ── a model for a scheduled job, as a systemd drop-in ──────────────────────

def _spec(**extra):
    payload = {"name": "daily-refresh", "command": ["/bin/true"], "cwd": "/tmp", "cadence": {"tier": "daily_light", "at": "03:00"}}
    payload.update(extra)
    return units.parse_daemon(payload)


def _fake_runner(argv):
    import subprocess

    return subprocess.CompletedProcess(argv, 0, "", "")


def test_the_dropin_is_exactly_one_environment_line() -> None:
    spec = _spec(model="qwen3.6:35b-a3b")
    assert units.dropin_files(spec) == {
        "faraday-daily-refresh.service.d/model.conf": "[Service]\nEnvironment=FARADAY_MODEL=qwen3.6:35b-a3b\n"
    }


def test_no_dropin_is_written_for_the_default() -> None:
    assert units.dropin_files(_spec()) == {}
    assert units.dropin_files(_spec(model="")) == {}


@pytest.mark.parametrize("bad", ["a b", "a\nb", "a\rb", "a;b", "a=b"])
def test_a_model_with_a_space_or_line_break_is_refused(bad: str) -> None:
    with pytest.raises(units.UnitError):
        _spec(model=bad)


def test_the_model_round_trips_and_is_left_out_when_empty() -> None:
    assert _spec(model="m:1").as_dict()["model"] == "m:1"
    assert "model" not in _spec().as_dict()


def test_a_template_unit_still_gets_the_dropin(tmp_path) -> None:
    folder = tmp_path / "tpl"
    folder.mkdir()
    (folder / "faraday-daily-refresh.service").write_text("[Service]\nExecStart=/bin/true\n")
    (folder / "faraday-daily-refresh.timer").write_text("[Timer]\nOnCalendar=daily\n")
    spec = _spec(model="m:1", template_dir=str(folder))
    assert "faraday-daily-refresh.service.d/model.conf" in units.expected_files([spec])


def test_apply_renders_the_dropin_and_clearing_the_model_removes_it(tmp_path) -> None:
    render, install = tmp_path / "render", tmp_path / "user"
    units.apply([_spec(model="m:1")], unit_dir=render, user_dir=install, run=True, runner=_fake_runner)
    rendered = render / "faraday-daily-refresh.service.d" / "model.conf"
    linked = install / "faraday-daily-refresh.service.d" / "model.conf"
    assert rendered.read_text() == "[Service]\nEnvironment=FARADAY_MODEL=m:1\n"
    assert linked.is_symlink() and linked.resolve() == rendered.resolve()
    units.apply([_spec()], unit_dir=render, user_dir=install, run=True, runner=_fake_runner)
    assert not rendered.exists() and not linked.exists()
    assert not (render / "faraday-daily-refresh.service.d").exists()
    assert not (install / "faraday-daily-refresh.service.d").exists()
