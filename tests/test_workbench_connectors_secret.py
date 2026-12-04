from __future__ import annotations

import json
import stat

import pytest

from faraday_ops import init_wizard
from faraday_ops.control.server import WRITE_ROUTES
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.service import WorkbenchService


def bare_service(cfg):
    service = object.__new__(WorkbenchService)
    service.cfg = cfg
    return service


def test_connector_secret_route_is_registered():
    assert "/v1/workbench/connectors/secret" in WRITE_ROUTES


def test_save_connector_secret_writes_mode_0600_without_returning_value(tmp_path):
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    result = service.save_connector_secret("GITHUB_TOKEN", "  ghp_secret  ")

    secret_path = tmp_path / "secrets.env"
    assert result == {"ok": True, "env": "GITHUB_TOKEN", "saved": True}
    assert "ghp_secret" not in json.dumps(result)
    assert secret_path.read_text(encoding="utf-8") == "GITHUB_TOKEN=ghp_secret\n"
    assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600


def test_save_connector_secret_preserves_declared_and_builtin_names(tmp_path):
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    assert service.save_connector_secret("HA_TOKEN", "ha-secret")["saved"] is True
    assert service.save_connector_secret("GEMINI_API_KEY", "gemini-secret")["saved"] is True


@pytest.mark.parametrize("name", ["github_token", "A", "A-B", "X" * 65, ""])
def test_save_connector_secret_rejects_invalid_names(tmp_path, name):
    service = bare_service({"offload": {"secrets_file": str(tmp_path / "secrets.env")}})
    with pytest.raises(WorkbenchError) as caught:
        service.save_connector_secret(name, "secret")
    assert caught.value.status == 400
    assert caught.value.code == "invalid_env_name"


def test_save_connector_secret_rejects_unknown_declared_name(tmp_path):
    service = bare_service({"offload": {"secrets_file": str(tmp_path / "secrets.env")}})
    with pytest.raises(WorkbenchError) as caught:
        service.save_connector_secret("UNKNOWN_TOKEN", "secret")
    assert caught.value.status == 400
    assert caught.value.code == "invalid_env_name"


def test_save_connector_secret_rejects_empty_value(tmp_path):
    service = bare_service({"offload": {"secrets_file": str(tmp_path / "secrets.env")}})
    with pytest.raises(WorkbenchError) as caught:
        service.save_connector_secret("GITHUB_TOKEN", "   ")
    assert caught.value.status == 400
    assert caught.value.code == "invalid_secret"


def test_default_secrets_path_is_hermetic_when_not_configured(tmp_path, monkeypatch):
    target = tmp_path / "default-secrets.env"
    monkeypatch.setattr(init_wizard, "DEFAULT_SECRETS", target)
    service = bare_service({})

    service.save_connector_secret("NOTION_TOKEN", "notion-secret")

    assert target.read_text(encoding="utf-8") == "NOTION_TOKEN=notion-secret\n"


@pytest.mark.parametrize("bad_secret", ["good\nOTHER=bad", "good\rOTHER=bad", "good\x00bad"])
def test_save_connector_secret_rejects_control_chars_and_newlines(tmp_path, bad_secret):
    secret_path = tmp_path / "secrets.env"
    service = bare_service({"offload": {"secrets_file": str(secret_path)}})
    with pytest.raises(WorkbenchError) as caught:
        service.save_connector_secret("GITHUB_TOKEN", bad_secret)
    assert caught.value.status == 400
    assert caught.value.code == "invalid_secret"
    assert not secret_path.exists()


@pytest.mark.parametrize("bad_secret", ["good\nOTHER=bad", "good\rOTHER=bad", "good\x00bad"])
def test_write_secret_env_rejects_newlines_and_nul(tmp_path, bad_secret):
    secret_path = tmp_path / "secrets.env"
    with pytest.raises(ValueError):
        init_wizard.write_secret_env(secret_path, {"GITHUB_TOKEN": bad_secret})
    assert not secret_path.exists()


def test_write_secret_env_creates_with_mode_0600_atomically(tmp_path, monkeypatch):
    secret_path = tmp_path / "secrets.env"
    seen_modes: list[int | None] = []
    real_atomic = init_wizard.fsutil.atomic_write_text

    def spy_atomic(path, text, *, mode=None):
        seen_modes.append(mode)
        return real_atomic(path, text, mode=mode)

    monkeypatch.setattr(init_wizard.fsutil, "atomic_write_text", spy_atomic)
    init_wizard.write_secret_env(secret_path, {"GITHUB_TOKEN": "ghp_123"})
    assert seen_modes == [0o600]
    assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600
