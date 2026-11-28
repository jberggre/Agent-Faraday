"""`faraday offload --install-missing` ran installers, including `curl | bash`, without asking.
An independent review (2026-11-28) flagged it; the installers now show their commands first."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops import offload
from test_offload import make_cfg

PY = sys.executable


def _cfg(tmp_path: Path) -> dict:
    return make_cfg(
        tmp_path,
        providers=[
            {
                "name": "ghost",
                "mode": "batch",
                "command": ["definitely-not-installed-xyz", "{prompt}"],
                "install": ["echo", "installing ghost"],
                "timeout_s": 5,
            }
        ],
    )


def _spy(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv, *a, **k):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(offload.subprocess, "run", run)
    return calls


def test_a_declined_confirmation_runs_nothing(tmp_path: Path, monkeypatch) -> None:
    calls = _spy(monkeypatch)
    seen: list = []
    report = offload.install_missing(_cfg(tmp_path), confirm=lambda pending: seen.append(pending) or False)
    assert calls == []
    assert seen == [[("ghost", ["echo", "installing ghost"])]]
    assert report[0]["declined"] is True and report[0]["ran"] is False


def test_an_accepted_confirmation_runs_the_installer(tmp_path: Path, monkeypatch) -> None:
    calls = _spy(monkeypatch)
    report = offload.install_missing(_cfg(tmp_path), confirm=lambda pending: True)
    assert calls == [["echo", "installing ghost"]]
    assert report[0]["ran"] is True


def test_a_dry_run_never_asks(tmp_path: Path, monkeypatch) -> None:
    calls = _spy(monkeypatch)
    asked: list = []
    offload.install_missing(_cfg(tmp_path), dry_run=True, confirm=lambda pending: asked.append(1) or True)
    assert calls == [] and asked == []


def test_nothing_to_install_asks_nothing(tmp_path: Path, monkeypatch) -> None:
    _spy(monkeypatch)
    asked: list = []
    cfg = make_cfg(tmp_path)  # the fake provider is python, which is installed
    offload.install_missing(cfg, confirm=lambda pending: asked.append(1) or True)
    assert asked == []


def test_the_cli_refuses_installers_without_a_terminal_or_yes(tmp_path: Path, monkeypatch, capsys) -> None:
    from faraday_ops import cli

    calls = _spy(monkeypatch)
    monkeypatch.setattr(cli.config_mod, "load", lambda *a, **k: _cfg(tmp_path)) if hasattr(cli, "config_mod") else None
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    code = cli.main(["offload", "--install-missing"])
    assert calls == [], "an installer ran with no terminal and no --yes"
    assert code != 0
    assert "--yes" in capsys.readouterr().err


def test_the_cli_runs_installers_when_told_yes(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import cli

    calls = _spy(monkeypatch)
    monkeypatch.setattr(cli.config_mod, "load", lambda *a, **k: _cfg(tmp_path)) if hasattr(cli, "config_mod") else None
    code = cli.main(["offload", "--install-missing", "--yes"])
    assert ["echo", "installing ghost"] in calls
    assert code == 0
