"""Tests for faraday_ops.config precedence logic and defaults."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.config import (
    ConfigError,
    data_dir,
    get,
    health_specs,
    ledger_path,
    order_book_path,
    require,
    telegram_settings,
)

# These tests exercise the default data directory, so the suite-wide per-test one is not applied.
pytestmark = pytest.mark.uses_default_data_dir

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_data_dir_env_var_wins(tmp_path, monkeypatch):
    env_path = str(tmp_path / "custom_data")
    monkeypatch.setenv("FARADAY_DATA_DIR", env_path)
    assert data_dir({}) == Path(env_path).expanduser()


def test_data_dir_uses_existing_sqlite_parent(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    cfg = {"storage": {"sqlite_path": str(store / "data.db")}}
    assert data_dir(cfg) == store


def test_data_dir_falls_back_when_sqlite_parent_is_missing(tmp_path):
    cfg = {"storage": {"sqlite_path": str(tmp_path / "ghost" / "data.db")}}
    assert data_dir(cfg) == REPO_ROOT / "data"


@pytest.mark.parametrize("helper", [ledger_path, order_book_path])
def test_path_helpers_use_data_dir(tmp_path, monkeypatch, helper):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    assert helper({}) == tmp_path / "faraday.db"


def test_health_specs_empty_without_site():
    assert health_specs({}) == []


def test_health_specs_http_check(tmp_path):
    cfg = {
        "operator": {
            "site": {"url": "http://127.0.0.1:8123/", "cwd": str(tmp_path)}
        }
    }
    assert health_specs(cfg)[0] == {
        "kind": "http",
        "url": "http://127.0.0.1:8123/",
        "expect_status": 200,
    }


def test_health_specs_backup_snapshot_check(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    assert health_specs({"backup": {"max_age_hours": 12}}) == [
        {
            "kind": "snapshot",
            "path": str(tmp_path / "data" / "backups"),
            "max_age_hours": 12.0,
        }
    ]


def test_health_specs_watch_the_daemon_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    assert health_specs({"daemon": {"loop_interval_s": 60}}) == [
        {
            "kind": "daemon",
            "path": str(tmp_path / "daemon_state.json"),
            "max_age_s": 180.0,
        }
    ]
    # A slower loop widens the window; the floor keeps a short one from
    # alerting on a single long tick.
    slow = health_specs({"daemon": {"loop_interval_s": 300}})
    assert slow[0]["max_age_s"] == 900.0


def test_health_specs_backup_dir_override(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    specs = health_specs(
        {"backup": {"dir": str(tmp_path / "copies"), "max_age_hours": 48}}
    )
    assert specs[0]["path"] == str(tmp_path / "copies")
    assert specs[0]["max_age_hours"] == 48.0


def test_health_specs_no_tls_check_for_http_public_url():
    cfg = {"storefront": {"public_url": "http://example.com"}}
    assert health_specs(cfg) == []


def test_telegram_settings_defaults():
    assert telegram_settings({"operator": {}}) == {
        "token_env": "FARADAY_TELEGRAM_TOKEN",
        "chat_env": "FARADAY_TELEGRAM_CHAT_ID",
        "persona": "nebula",
        "dedupe_window_s": 1800.0,
    }


def test_telegram_settings_overrides():
    cfg = {
        "operator": {
            "telegram": {
                "env_token": "CUSTOM_TOKEN",
                "env_chat_id": "CUSTOM_CHAT",
                "infra_persona": "orbit",
                "dedupe_window_s": 600.5,
            }
        }
    }
    assert telegram_settings(cfg) == {
        "token_env": "CUSTOM_TOKEN",
        "chat_env": "CUSTOM_CHAT",
        "persona": "orbit",
        "dedupe_window_s": 600.5,
    }


def test_require_raises_on_missing_key():
    with pytest.raises(ConfigError, match="config is missing a.b.c"):
        require({}, "a", "b", "c")


def test_get_returns_default_when_key_missing():
    assert get({}, "a", "b", default="fallback") == "fallback"


def test_get_returns_nested_value():
    assert get({"storage": {"sqlite_path": "db.sqlite"}}, "storage", "sqlite_path") == "db.sqlite"
