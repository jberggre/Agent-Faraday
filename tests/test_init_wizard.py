"""Tests for the first-run wizard. Every write stays under tmp_path."""
from __future__ import annotations

import io
import json
import stat
import sys
from types import SimpleNamespace

import pytest

from faraday_ops import cli, hardware, init_wizard, modelplan
from faraday_ops.workbench import sandbox


def _fake_pick(model_id: str = "test-worker") -> SimpleNamespace:
    return SimpleNamespace(entry=SimpleNamespace(id=model_id))


@pytest.fixture
def wizard_env(monkeypatch):
    """Keep the wizard away from real hardware and the real sandbox."""
    monkeypatch.setattr(hardware, "detect", lambda: SimpleNamespace())
    monkeypatch.setattr(modelplan, "load_catalog", lambda: None)
    monkeypatch.setattr(
        modelplan,
        "recommend",
        lambda hw, catalog: SimpleNamespace(picks={"worker": _fake_pick()}),
    )
    monkeypatch.setattr(sandbox, "available", lambda: True)
    monkeypatch.setattr(sandbox, "diagnose", lambda: (True, ""))


def test_write_secret_env_preserves_updates_and_locks_down(tmp_path):
    path = tmp_path / "nested" / "secrets.env"
    path.parent.mkdir()
    path.write_text("# keep this comment\nKEEP=old\nUPDATE=old\n", encoding="utf-8")

    result = init_wizard.write_secret_env(
        path, {"UPDATE": "new", "NEW": "value", "EMPTY": ""}
    )

    text = path.read_text(encoding="utf-8")
    assert result == path
    assert "# keep this comment" in text
    assert "KEEP=old" in text
    assert "UPDATE=new" in text and "UPDATE=old" not in text
    assert "NEW=value" in text
    assert "EMPTY" not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_write_secret_env_creates_parent_directories(tmp_path):
    path = tmp_path / "a" / "b" / "secrets.env"

    init_wizard.write_secret_env(path, {"TOKEN": "x"})

    assert path.is_file()
    assert path.parent.is_dir()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_run_init_non_interactive_writes_secret_and_data(wizard_env, tmp_path):
    secrets = tmp_path / "config" / "secrets.env"
    data = tmp_path / "data"
    stdout = io.StringIO()

    result = init_wizard.run_init(
        {},
        experience_level="developer",
        engine="hosted",
        api_key_env="MY_KEY",
        api_key="super-secret",
        monthly_cap_usd=12.5,
        secrets_path=secrets,
        data_dir=data,
        stdout=stdout,
    )

    assert result == {
        "ok": True,
        "experience_level": "developer",
        "engine": "hosted",
        "recommended_model": "test-worker",
        "sandbox_ok": True,
        "sandbox_hint": "",
        "secrets_written": True,
        "monthly_cap_usd": 12.5,
    }
    assert data.is_dir()
    assert "MY_KEY=super-secret" in secrets.read_text(encoding="utf-8")
    assert "super-secret" not in stdout.getvalue()


def test_run_init_survives_a_hardware_probe_failure(wizard_env, monkeypatch, tmp_path):
    def boom():
        raise RuntimeError("no probes here")

    monkeypatch.setattr(hardware, "detect", boom)

    result = init_wizard.run_init(
        {},
        experience_level="never_coded",
        engine="local",
        data_dir=tmp_path / "data",
    )

    assert result["ok"] is True
    assert result["recommended_model"] is None


def test_run_init_reports_the_sandbox_fix(wizard_env, monkeypatch, tmp_path):
    monkeypatch.setattr(init_wizard.sys, "platform", "linux")  # the macOS message is a separate branch
    monkeypatch.setattr(sandbox, "available", lambda: False)
    monkeypatch.setattr(
        sandbox, "diagnose", lambda: (False, "bubblewrap is not installed.")
    )
    stdout = io.StringIO()

    result = init_wizard.run_init(
        {},
        experience_level="know_a_little",
        data_dir=tmp_path / "data",
        stdout=stdout,
    )

    assert result["sandbox_ok"] is False
    assert "sudo apt install bubblewrap" in result["sandbox_hint"]
    assert "tools/fix_sandbox.sh" in result["sandbox_hint"]
    assert "sudo apt install bubblewrap" in stdout.getvalue()


@pytest.mark.parametrize("bad", ["beginner", "", "DEVELOPER"])
def test_run_init_rejects_an_unknown_experience(wizard_env, tmp_path, bad):
    with pytest.raises(ValueError, match="experience_level"):
        init_wizard.run_init(
            {}, experience_level=bad, data_dir=tmp_path / "data"
        )


def test_run_init_interactive_asks_and_uses_answers(wizard_env, tmp_path):
    stdin = io.StringIO("2\nlocal\n\n")
    stdout = io.StringIO()

    result = init_wizard.run_init(
        {}, data_dir=tmp_path / "data", stdin=stdin, stdout=stdout
    )

    assert result["experience_level"] == "know_a_little"
    assert result["engine"] == "local"
    assert result["secrets_written"] is False
    assert "How much have you coded" in stdout.getvalue()


def test_run_init_interactive_writes_a_secret_without_echoing_it(wizard_env, tmp_path):
    secrets = tmp_path / "secrets.env"
    stdin = io.StringIO("developer\nhosted\nMY_KEY\nsecret-value\n")
    stdout = io.StringIO()

    result = init_wizard.run_init(
        {},
        secrets_path=secrets,
        data_dir=tmp_path / "data",
        stdin=stdin,
        stdout=stdout,
    )

    assert result["experience_level"] == "developer"
    assert result["secrets_written"] is True
    assert "MY_KEY=secret-value" in secrets.read_text(encoding="utf-8")
    assert "secret-value" not in stdout.getvalue()


def test_cli_init_non_interactive_json(capsys):
    code = cli.main(
        [
            "init",
            "--non-interactive",
            "--experience",
            "never_coded",
            "--engine",
            "local",
            "--json",
        ]
    )

    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["experience_level"] == "never_coded"
    assert code == 0


def test_run_init_interactive_reasks_after_a_bad_experience(wizard_env, tmp_path):
    stdin = io.StringIO("nope\n3\nlocal\n\n")
    stdout = io.StringIO()

    result = init_wizard.run_init(
        {}, data_dir=tmp_path / "data", stdin=stdin, stdout=stdout
    )

    assert result["experience_level"] == "developer"
    assert "Please choose" in stdout.getvalue()


def test_macos_wizard_sandbox_hint_has_no_apt(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "available", lambda: False)
    monkeypatch.setattr(sandbox, "diagnose", lambda: (False, "bwrap not found"))
    monkeypatch.setattr(sys, "platform", "darwin")

    ok, reason = init_wizard._sandbox_status()

    assert ok is False
    assert "apt" not in reason
    assert "fix_sandbox.sh" not in reason
