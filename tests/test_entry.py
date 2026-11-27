"""One command, one credential resolution: the shell sees what the unit sees."""
from __future__ import annotations

from faraday_ops import cli, entry
from faraday_ops.notify import RecordingNotifier, TelegramNotifier


def test_hydration_reads_the_unit_file_and_never_overwrites(tmp_path):
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text(
        "FARADAY_TELEGRAM_TOKEN=from-file\n"
        "FARADAY_TELEGRAM_CHAT_ID=42\n"
        "# a comment\n"
        "EMPTY=\n",
        encoding="utf-8",
    )
    environ = {"FARADAY_TELEGRAM_TOKEN": "from-env"}

    added = entry.hydrate(secret_file, environ=environ)

    assert environ["FARADAY_TELEGRAM_TOKEN"] == "from-env"
    assert environ["FARADAY_TELEGRAM_CHAT_ID"] == "42"
    assert "EMPTY" not in environ
    assert added == ["FARADAY_TELEGRAM_CHAT_ID"]


def test_a_missing_file_is_not_an_error(tmp_path):
    assert entry.hydrate(tmp_path / "absent.env") == []


def test_check_builds_a_delivering_notifier_after_hydration(monkeypatch, tmp_path):
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text(
        "FARADAY_TELEGRAM_TOKEN=123:abc\nFARADAY_TELEGRAM_CHAT_ID=42\n", encoding="utf-8"
    )
    monkeypatch.delenv("FARADAY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_CHAT_ID", raising=False)
    cfg = {"operator": {"telegram": {}}}

    # Before hydration this is the divergence: a shell prints instead of sending.
    assert isinstance(cli.build_notifier(cfg), RecordingNotifier)

    entry.hydrate(secret_file)

    assert isinstance(cli.build_notifier(cfg), TelegramNotifier)
    # Register restoration for the two names hydration wrote into os.environ.
    monkeypatch.delenv("FARADAY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_CHAT_ID", raising=False)


def test_the_secrets_file_can_be_redirected_away_from_the_machine(monkeypatch, tmp_path):
    wanted = tmp_path / "drill.env"
    monkeypatch.setenv(entry.SECRETS_FILE_ENV, str(wanted))

    assert (
        entry.secrets_path({"offload": {"secrets_file": "/etc/faraday/secrets.env"}})
        == wanted
    )
    assert entry.hydrate() == []


def test_the_configured_file_is_used_when_nothing_redirects_it(monkeypatch, tmp_path):
    monkeypatch.delenv(entry.SECRETS_FILE_ENV, raising=False)
    wanted = tmp_path / "configured.env"

    assert entry.secrets_path({"offload": {"secrets_file": str(wanted)}}) == wanted


def test_main_hydrates_before_the_cli_runs(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(entry, "hydrate", lambda *_args, **_kwargs: calls.append("hydrate") or [])
    monkeypatch.setattr(entry, "cli_main", lambda argv=None: calls.append("cli") or 0)

    assert entry.main(["check"]) == 0
    assert calls == ["hydrate", "cli"]
