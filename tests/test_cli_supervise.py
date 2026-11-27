from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

from faraday_ops import cli, paths
from faraday_ops.notify import RecordingNotifier


class FakeSupervisor:
    action = "probe_flaky"

    def __init__(self, _config, notifier=None) -> None:
        self.notifier = notifier

    def supervise_once(self) -> SimpleNamespace:
        return SimpleNamespace(action=self.action, detail="test detail", restarts=0)

    def stop(self) -> None:
        pass


def _configure(monkeypatch, tmp_path, action: str):
    notifier = RecordingNotifier()
    monkeypatch.setattr(cli, "build_notifier", lambda _cfg: notifier)
    monkeypatch.setattr(cli.config_mod, "site_config", lambda _cfg: object())
    monkeypatch.setattr(
        cli,
        "SiteSupervisor",
        lambda _config, notifier=None: type(
            "Supervisor", (FakeSupervisor,), {"action": action}
        )(_config, notifier),
    )
    monkeypatch.setattr(paths, "state_file", lambda name, override=None: tmp_path / name)
    cfg = {"operator": {"site": {}, "health_interval_s": 60}}
    return notifier, cfg


def test_a_first_probe_miss_is_transient_and_does_not_alert(
    monkeypatch, tmp_path, capsys
) -> None:
    notifier, cfg = _configure(monkeypatch, tmp_path, "probe_flaky")

    code = cli.cmd_supervise(cfg, argparse.Namespace(once=True))

    assert code == 0
    assert notifier.messages == []
    assert "transient" in capsys.readouterr().out
    latch = json.loads((tmp_path / "watchdog-latch.json").read_text(encoding="utf-8"))
    assert latch["failing"] is False


def test_a_successful_restart_sends_one_notice_when_no_failure_was_latched(
    monkeypatch, tmp_path
) -> None:
    notifier, cfg = _configure(monkeypatch, tmp_path, "restarted")

    code = cli.cmd_supervise(cfg, argparse.Namespace(once=True))

    assert code == 0
    assert len(notifier.messages) == 1
    assert "restarted" in notifier.messages[0]
