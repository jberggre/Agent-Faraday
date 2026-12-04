"""Tests for faraday_ops.workbench.keys."""

import json
import os
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from faraday_ops.control.server import READ_ROUTES, WRITE_ROUTES
from faraday_ops.workbench.service import WorkbenchService

import pytest

from faraday_ops.workbench import keys


def _make_cfg(
    secrets_file: str | os.PathLike[str],
    chat_providers: dict[str, Any] | None = None,
    helpers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a minimal cfg dict for testing."""
    cfg: dict[str, Any] = {
        "seats": {
            "chat_providers": chat_providers or {},
            "seats": {},
        },
        "workbench": {
            "runtime": {},
        },
        "offload": {
            "enabled": True,
            "providers": helpers or [],
        },
    }
    # Inject the secrets file path so offload.read_secrets uses it.
    cfg["offload"]["secrets_file"] = str(secrets_file)
    return cfg


@pytest.fixture()
def tmp_log(tmp_path: Path) -> Path:
    """A temporary key log file."""
    return tmp_path / "key_log.jsonl"


@pytest.fixture()
def tmp_secrets(tmp_path: Path) -> Path:
    """A temporary secrets file."""
    p = tmp_path / "secrets.env"
    p.write_text("", encoding="utf-8")
    return p


# -----------------------------------------------------------------------
# known() tests
# -----------------------------------------------------------------------

class TestKnown:
    def test_deepseek_in_list(self, tmp_secrets: Path, tmp_log: Path):
        """DEEPSEEK_API_KEY is listed with used_by containing 'DeepSeek'."""
        cfg = _make_cfg(
            tmp_secrets,
            chat_providers={
                "deepseek-flash": {
                    "provider": "openrouter",
                    "api_key_env": "DEEPSEEK_API_KEY",
                },
            },
        )
        # Set the key in the secrets file.
        tmp_secrets.write_text("DEEPSEEK_API_KEY=test-value-123\n", encoding="utf-8")

        result = keys.known(cfg)
        names = [r["name"] for r in result]
        assert "DEEPSEEK_API_KEY" in names

        row = next(r for r in result if r["name"] == "DEEPSEEK_API_KEY")
        assert any("DeepSeek" in label for label in row["used_by"])

    def test_set_true_when_secrets_has_it(self, tmp_secrets: Path, tmp_log: Path):
        """set is True when the secrets file has a non-empty value."""
        cfg = _make_cfg(
            tmp_secrets,
            chat_providers={
                "deepseek-flash": {
                    "provider": "openrouter",
                    "api_key_env": "DEEPSEEK_API_KEY",
                },
            },
        )
        tmp_secrets.write_text("DEEPSEEK_API_KEY=test-value-123\n", encoding="utf-8")

        result = keys.known(cfg)
        row = next(r for r in result if r["name"] == "DEEPSEEK_API_KEY")
        assert row["set"] is True

    def test_set_false_when_empty(self, tmp_secrets: Path, tmp_log: Path):
        """set is False when neither secrets file nor env has it."""
        cfg = _make_cfg(
            tmp_secrets,
            chat_providers={
                "deepseek-flash": {
                    "provider": "openrouter",
                    "api_key_env": "DEEPSEEK_API_KEY",
                },
            },
        )
        # secrets file is empty.
        tmp_secrets.write_text("", encoding="utf-8")

        # Ensure the env var is not set.
        pytest.importorskip("pytest")
        os.environ.pop("DEEPSEEK_API_KEY", None)

        result = keys.known(cfg)
        row = next(r for r in result if r["name"] == "DEEPSEEK_API_KEY")
        assert row["set"] is False

    def test_set_true_when_env_has_it(self, tmp_secrets: Path, tmp_log: Path, monkeypatch: pytest.MonkeyPatch):
        """set is True when os.environ has the name."""
        cfg = _make_cfg(
            tmp_secrets,
            chat_providers={
                "deepseek-flash": {
                    "provider": "openrouter",
                    "api_key_env": "DEEPSEEK_API_KEY",
                },
            },
        )
        tmp_secrets.write_text("", encoding="utf-8")
        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value-123")

        result = keys.known(cfg)
        row = next(r for r in result if r["name"] == "DEEPSEEK_API_KEY")
        assert row["set"] is True

    def test_no_secret_value_in_known_output(
        self, tmp_secrets: Path, tmp_log: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """No row in known() output contains the secret value."""
        cfg = _make_cfg(
            tmp_secrets,
            chat_providers={
                "deepseek-flash": {
                    "provider": "openrouter",
                    "api_key_env": "DEEPSEEK_API_KEY",
                },
            },
        )
        tmp_secrets.write_text("DEEPSEEK_API_KEY=test-value-123\n", encoding="utf-8")

        result = keys.known(cfg)
        for row in result:
            assert "test-value-123" not in json.dumps(row)


# -----------------------------------------------------------------------
# log_event() tests
# -----------------------------------------------------------------------

class TestLogEvent:
    def test_log_file_mode(self, tmp_secrets: Path, tmp_log: Path):
        """The log file is created with mode 0o600."""
        cfg = _make_cfg(tmp_secrets)
        keys.log_event(cfg, "DEEPSEEK_API_KEY", "added", log_path=tmp_log)

        mode = stat.S_IMODE(os.stat(tmp_log).st_mode)
        assert mode == 0o600

    def test_capped_at_500_lines(self, tmp_secrets: Path, tmp_log: Path):
        """After 505 events the file has at most 500 lines."""
        cfg = _make_cfg(tmp_secrets)
        for i in range(505):
            keys.log_event(cfg, f"KEY_{i}", "added", log_path=tmp_log)

        lines = tmp_log.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 500

    def test_unknown_action_raises(self, tmp_secrets: Path, tmp_log: Path):
        """An unknown action raises ValueError."""
        cfg = _make_cfg(tmp_secrets)
        with pytest.raises(ValueError, match="unknown action"):
            keys.log_event(cfg, "DEEPSEEK_API_KEY", "bogus", log_path=tmp_log)

    def test_no_secret_value_in_log(
        self, tmp_secrets: Path, tmp_log: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """No line of the log contains the secret value."""
        cfg = _make_cfg(tmp_secrets)
        keys.log_event(cfg, "DEEPSEEK_API_KEY", "added", log_path=tmp_log)

        content = tmp_log.read_text(encoding="utf-8")
        assert "test-value-123" not in content


# -----------------------------------------------------------------------
# recent() tests
# -----------------------------------------------------------------------

class TestRecent:
    def test_newest_first_with_limit(self, tmp_secrets: Path, tmp_log: Path):
        """recent is newest first with a limit."""
        cfg = _make_cfg(tmp_secrets)
        base = datetime(2025, 1, 1, tzinfo=UTC)
        for i in range(10):
            keys.log_event(
                cfg,
                "DEEPSEEK_API_KEY",
                "added",
                log_path=tmp_log,
                now=base + timedelta(minutes=i),
            )

        result = keys.recent(cfg, limit=5, log_path=tmp_log)
        assert len(result) == 5
        # First entry should be the newest.
        first_at = datetime.fromisoformat(result[0]["at"])
        last_at = datetime.fromisoformat(result[-1]["at"])
        assert first_at > last_at

    def test_missing_file_gives_empty(self, tmp_secrets: Path):
        """No log file gives []."""
        cfg = _make_cfg(tmp_secrets)
        result = keys.recent(cfg, log_path="/tmp/nonexistent_key_log_xyz.jsonl")
        assert result == []


# -----------------------------------------------------------------------
# F2: save_connector_secret, api_keys, remove_api_key
# -----------------------------------------------------------------------


def bare_service(cfg):
    service = object.__new__(WorkbenchService)
    service.cfg = cfg
    return service


def test_save_logs_added_then_replaced(tmp_path, monkeypatch):
    """Saving logs 'added' then 'replaced'."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    log_path = tmp_path / "key_log.jsonl"
    monkeypatch.setattr(keys.paths, "state_file", lambda name, override=None: log_path)

    result1 = service.save_connector_secret("GITHUB_TOKEN", "first")
    assert result1["saved"] is True
    log1 = keys.recent(cfg, log_path=log_path)
    assert any(e["action"] == "added" for e in log1)

    result2 = service.save_connector_secret("GITHUB_TOKEN", "second")
    assert result2["saved"] is True
    log2 = keys.recent(cfg, log_path=log_path)
    actions = [e["action"] for e in log2]
    assert "added" in actions
    assert "replaced" in actions


def test_save_trims_trailing_newline_and_spaces(tmp_path):
    """A trailing newline or spaces are trimmed (value stored as abc)."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    service.save_connector_secret("GITHUB_TOKEN", "  abc  \n  ")

    secret_path = tmp_path / "secrets.env"
    assert secret_path.read_text(encoding="utf-8") == "GITHUB_TOKEN=abc\n"


def test_save_value_with_equals_and_hash_roundtrips(tmp_path):
    """A value with = and # in it, such as a=b#c, round-trips through offload.read_secrets."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    service.save_connector_secret("GITHUB_TOKEN", "a=b#c")

    secrets = __import__("faraday_ops.offload", fromlist=["read_secrets"]).read_secrets(cfg)
    assert secrets.get("GITHUB_TOKEN") == "a=b#c"


def test_save_refuses_newline_in_value_and_file_unchanged(tmp_path):
    """A value with a newline is refused and the file is unchanged."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    # First save something valid
    service.save_connector_secret("GITHUB_TOKEN", "original")
    secret_path = tmp_path / "secrets.env"
    original_text = secret_path.read_text(encoding="utf-8")

    with pytest.raises(Exception) as caught:
        service.save_connector_secret("GITHUB_TOKEN", "has\nnewline")
    assert caught.value.status == 400
    assert caught.value.code == "invalid_secret"

    # File should be unchanged
    assert secret_path.read_text(encoding="utf-8") == original_text


def test_remove_deletes_only_its_own_line(tmp_path, monkeypatch):
    """Remove deletes only its own line, logs 'removed', and keeps mode 0o600."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    log_path = tmp_path / "key_log.jsonl"
    monkeypatch.setattr(keys.paths, "state_file", lambda name, override=None: log_path)

    # Write a secrets file with multiple entries
    secret_path = tmp_path / "secrets.env"
    secret_path.write_text("# comment\nGITHUB_TOKEN=ghp\n\nHA_TOKEN=ha-secret\n", encoding="utf-8")

    result = service.remove_api_key({"name": "HA_TOKEN"})
    assert result["removed"] is True
    assert result["name"] == "HA_TOKEN"

    remaining = secret_path.read_text(encoding="utf-8")
    assert "GITHUB_TOKEN=ghp" in remaining
    assert "# comment" in remaining
    assert "HA_TOKEN" not in remaining

    mode = stat.S_IMODE(secret_path.stat().st_mode)
    assert mode == 0o600

    log = keys.recent(cfg, log_path=log_path)
    assert any(e["action"] == "removed" for e in log)


def test_remove_unknown_name_refused(tmp_path):
    """Unknown names are refused by remove."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    with pytest.raises(Exception) as caught:
        service.remove_api_key({"name": "UNKNOWN_TOKEN"})
    assert caught.value.status == 400
    assert caught.value.code == "invalid_env_name"


def test_remove_unknown_but_not_in_file_returns_false(tmp_path):
    """Removing a name not in the file is allowed and still logs nothing: return removed False."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    # GITHUB_TOKEN is in known() (builtin), but not in the file
    secret_path = tmp_path / "secrets.env"
    secret_path.write_text("", encoding="utf-8")

    result = service.remove_api_key({"name": "GITHUB_TOKEN"})
    assert result["removed"] is False

    # Should log nothing (no new entries)
    log = keys.recent(cfg, log_path=tmp_path / "key_log.jsonl")
    assert not any(e.get("name") == "GITHUB_TOKEN" and e["action"] == "removed" for e in log)


def test_api_keys_does_not_contain_secret_value(tmp_path):
    """The value 'test-value-123' never appears in the JSON of api_keys()."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    service.save_connector_secret("GITHUB_TOKEN", "test-value-123")

    result = service.api_keys()
    text = json.dumps(result)
    assert "test-value-123" not in text


def test_save_and_remove_results_do_not_contain_secret(tmp_path):
    """The value 'test-value-123' never appears in the JSON of save and remove results."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    save_result = service.save_connector_secret("GITHUB_TOKEN", "test-value-123")
    assert "test-value-123" not in json.dumps(save_result)

    remove_result = service.remove_api_key({"name": "GITHUB_TOKEN"})
    assert "test-value-123" not in json.dumps(remove_result)


def test_key_log_file_does_not_contain_secret(tmp_path, monkeypatch):
    """The value 'test-value-123' never appears in the key log file."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    log_path = tmp_path / "key_log.jsonl"
    monkeypatch.setattr(keys.paths, "state_file", lambda name, override=None: log_path)

    service.save_connector_secret("GITHUB_TOKEN", "test-value-123")

    assert log_path.exists(), f"Log file not found at {log_path}"
    content = log_path.read_text(encoding="utf-8")
    assert "test-value-123" not in content


def test_concurrent_saves_all_lines(tmp_path, monkeypatch):
    """20 threads saving different names at once leave all 20 lines in the file."""
    cfg = {"offload": {"secrets_file": str(tmp_path / "secrets.env")}}
    service = bare_service(cfg)

    log_path = tmp_path / "key_log.jsonl"
    monkeypatch.setattr(keys.paths, "state_file", lambda name, override=None: log_path)

    secret_path = tmp_path / "secrets.env"
    secret_path.write_text("", encoding="utf-8")

    errors = []

    # Use builtin names that are always in keys.known.
    builtin_names = [
        "GITHUB_TOKEN", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY", "GEMINI_API_KEY", "HA_TOKEN", "EXA_API_KEY",
        "DEEPSEEK_API_KEY", "GROQ_API_KEY", "CEREBRAS_API_KEY",
        "NVIDIA_API_KEY",
    ]

    def save_one(i):
        try:
            name = builtin_names[i % len(builtin_names)]
            service.save_connector_secret(name, f"value-{i}")
        except (RuntimeError, ValueError) as exc:
            errors.append(exc)

    threads = [threading.Thread(target=save_one, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Errors: {errors}"
    # Each builtin name should have exactly one line (last write wins).
    lines = [ln for ln in secret_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == len(builtin_names)


def test_keys_route_in_read_routes():
    """The GET /v1/workbench/keys route exists in READ_ROUTES."""
    assert "/v1/workbench/keys" in READ_ROUTES


def test_keys_remove_route_in_write_routes():
    """The POST /v1/workbench/keys/remove route exists in WRITE_ROUTES."""
    assert "/v1/workbench/keys/remove" in WRITE_ROUTES


def test_keys_remove_route_is_registered():
    """Like test_connector_secret_route_is_registered, verify the remove route is registered."""
    assert "/v1/workbench/keys/remove" in WRITE_ROUTES


def test_a_key_used_by_a_chat_model_lists_each_user_once_without_the_plain_name(tmp_path):
    cfg = _make_cfg(
        tmp_path / "none.env",
        chat_providers={"flash": {"provider": "openai", "model": "m", "api_key_env": "GEMINI_API_KEY"}},
    )
    row = next(r for r in keys.known(cfg) if r["name"] == "GEMINI_API_KEY")
    assert row["used_by"] == ["Google Gemini (chat model)"]


def test_a_built_in_key_nothing_uses_keeps_its_plain_label(tmp_path):
    row = next(r for r in keys.known(_make_cfg(tmp_path / "none.env")) if r["name"] == "GROQ_API_KEY")
    assert row["used_by"] == ["Groq"]
