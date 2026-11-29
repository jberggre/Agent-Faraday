"""The terminal window is a best-effort view of the watch log."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from faraday_ops import offload, watchlog

PY = sys.executable
HOSTILE = "\x1b]0;borrowed title\x07Fix \x1b[31mthe \x1b[0mthing\x00 now\n"


def _cfg(tmp_path: Path, *, max_windows: int = 2) -> dict:
    return {
        "data_dir": str(tmp_path),
        "offload": {
            "enabled": True,
            "watch": "window",
            "watch_linger_s": 7,
            "watch_max_windows": max_windows,
            "cwd_roots": [str(tmp_path)],
            "providers": [
                {
                    "name": "fake",
                    "mode": "batch",
                    "command": [PY, "-c", "print('WINDOW-OUTPUT')"],
                    "timeout_s": 10,
                }
            ],
        },
    }


def _log(tmp_path: Path, cfg: dict, title: str = HOSTILE) -> watchlog.WatchLog:
    return watchlog.create_at(tmp_path / "watch" / "example.log", cfg, "fake", title)


def _desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":9")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/fake-bus")
    monkeypatch.setattr(watchlog.sys, "platform", "linux")


def test_window_uses_an_argument_list_and_a_sanitized_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _desktop(monkeypatch)
    cfg = _cfg(tmp_path)
    log = _log(tmp_path, cfg)
    calls: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(watchlog.shutil, "which", lambda name: "/usr/bin/gnome-terminal")
    monkeypatch.setattr(watchlog, "_watcher_processes", lambda: [])

    reason = watchlog.open_window(
        log,
        cfg,
        launcher=lambda argv, **kwargs: calls.append((argv, kwargs)),
    )

    assert reason is None
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == [
        "/usr/bin/gnome-terminal",
        f"--title={watchlog.sanitize(HOSTILE)}",
        "--",
        PY,
        "-m",
        "faraday_ops",
        "watch",
        "--file",
        str(log.path),
        "--linger",
        "7",
    ]
    assert "shell" not in kwargs
    assert "\x1b" not in argv[1] and "\x00" not in argv[1]


@pytest.mark.parametrize("missing", ["display", "wayland-and-display", "dbus", "gnome", "linux"])
def test_missing_guards_fall_back_to_log_and_record_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _desktop(monkeypatch)
    if missing == "display":
        monkeypatch.delenv("DISPLAY")
    if missing == "wayland-and-display":
        monkeypatch.delenv("DISPLAY")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.setattr(watchlog.sys, "platform", "win32")
    if missing == "dbus":
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS")
    if missing == "gnome":
        monkeypatch.setattr(watchlog.shutil, "which", lambda name: None)
    if missing == "linux":
        monkeypatch.setattr(watchlog.sys, "platform", "darwin")
    if missing not in ("gnome", "linux"):
        monkeypatch.setattr(watchlog.shutil, "which", lambda name: "/usr/bin/gnome-terminal")
    cfg = _cfg(tmp_path)
    log = _log(tmp_path, cfg)
    monkeypatch.setattr(watchlog, "_watcher_processes", lambda: [])
    launched: list[list[str]] = []

    reason = watchlog.open_window(
        log, cfg, launcher=lambda argv, **kwargs: launched.append(argv)
    )

    assert reason
    assert launched == []
    assert "note=" in log.path.read_text(encoding="utf-8")
    assert watchlog.sanitize(reason) in log.path.read_text(encoding="utf-8")


def test_window_cap_counts_watcher_processes_not_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _desktop(monkeypatch)
    monkeypatch.setattr(watchlog.shutil, "which", lambda name: "/usr/bin/gnome-terminal")
    cfg = _cfg(tmp_path, max_windows=1)
    log = _log(tmp_path, cfg)
    monkeypatch.setattr(
        watchlog,
        "_watcher_processes",
        lambda: [
            [PY, "-m", "faraday_ops", "watch", "--file", str(tmp_path / "other.log"), "--linger", "7"]
        ],
    )
    launched: list[list[str]] = []

    reason = watchlog.open_window(
        log, cfg, launcher=lambda argv, **kwargs: launched.append(argv)
    )

    assert "cap" in reason
    assert launched == []
    assert "cap" in log.path.read_text(encoding="utf-8")


def test_a_retry_reuses_the_window_and_a_launch_failure_never_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _desktop(monkeypatch)
    monkeypatch.setattr(watchlog.shutil, "which", lambda name: "/usr/bin/gnome-terminal")
    monkeypatch.setattr(watchlog, "_watcher_processes", lambda: [])
    launched: list[list[str]] = []
    monkeypatch.setattr(
        watchlog,
        "launch",
        lambda argv, **kwargs: launched.append(argv),
    )
    state = tmp_path / "retry.state"
    cfg = _cfg(tmp_path)
    cfg["offload"]["providers"][0]["command"] = [
        PY,
        "-c",
        "from pathlib import Path; import sys; p=Path(sys.argv[2]); "
        "(p.write_text('1'), print('EPROTO: TLS handshake failed', file=sys.stderr), sys.exit(2)) "
        "if not p.exists() else print('RETRY-OK')",
        "{prompt}",
        str(state),
    ]
    monkeypatch.setattr(offload, "TRANSIENT_BACKOFF_S", (0, 0))

    result = offload.run(cfg, "fake", "fix it", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True, result["reason"]
    assert result["retries"] == 1
    assert len(launched) == 1
    assert len(list((tmp_path / "watch").glob("*.log"))) == 1
    assert "[faraday: retry attempt=2]" in list((tmp_path / "watch").glob("*.log"))[0].read_text()

    def refuse(argv, **kwargs):
        raise OSError("no terminal")

    monkeypatch.setattr(watchlog, "launch", refuse)
    failed = offload.run(
        cfg, "fake", "fix it again", cwd=str(tmp_path), log_dir=tmp_path / "logs"
    )

    assert failed["ok"] is True, failed["reason"]
    note = max((tmp_path / "watch").glob("*.log"), key=lambda path: path.stat().st_mtime)
    assert "note=" in note.read_text(encoding="utf-8")
