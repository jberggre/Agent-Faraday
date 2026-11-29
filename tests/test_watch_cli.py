"""`faraday watch` follows the private log, not the helper's stdin."""
from __future__ import annotations

import io
import os
from contextlib import redirect_stdout
from pathlib import Path

from faraday_ops import active_agents, cli, paths, watchlog

NOW = 2_200_000_000.0
DAY = 86400.0


def _log(path: Path, marker: str) -> str:
    return (
        "[faraday: provider=fake title=Fix the thing started=2026-11-29T02:00:00+00:00]\n"
        f"\x1b[31m{marker}\x1b[0m\n"
        f"\x1b]0;title injection\x07{marker} again\n"
        "[faraday: exit=0 duration=1.00]\n"
    )


def test_active_registry_records_the_watch_log_and_title(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    log = tmp_path / "run.log"
    token = active_agents.register(
        "fake", state_dir=state_dir, watch_log=log, title="Fix the thing"
    )

    entry = active_agents.active(state_dir=state_dir)[0]

    assert entry["watch_log"] == str(log)
    assert entry["title"] == "Fix the thing"
    active_agents.release(token, state_dir=state_dir)


def test_follow_reaches_the_footer_then_lingers_and_exits(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "run.log"
    path.write_text(_log(path, "FOLLOW-MARK"), encoding="utf-8")
    waits: list[int] = []
    monkeypatch.setattr(watchlog.time, "sleep", waits.append)
    out = io.StringIO()

    with redirect_stdout(out):
        code = cli.main(["watch", "--file", str(path), "--linger", "3"])

    text = out.getvalue()
    assert code == 0
    assert "FOLLOW-MARK" in text
    assert "[faraday: exit=0 duration=1.00]" in text
    assert "[faraday: log complete]" in text
    assert "\x1b" not in text
    assert waits == [3]


def test_watch_follows_the_named_active_run(tmp_path: Path, monkeypatch) -> None:
    state_dir = paths.subdir("state")
    older = tmp_path / "older.log"
    newer = tmp_path / "newer.log"
    older.write_text(_log(older, "OLDER-MARK"), encoding="utf-8")
    newer.write_text(_log(newer, "NEWER-MARK"), encoding="utf-8")
    first = active_agents.register(
        "fake", state_dir=state_dir, watch_log=older, title="older task"
    )
    second = active_agents.register(
        "other", state_dir=state_dir, watch_log=newer, title="newer task"
    )
    monkeypatch.setattr(watchlog.time, "sleep", lambda _: None)
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            code = cli.main(["watch", "fake", "--linger", "0"])
    finally:
        active_agents.release(first, state_dir=state_dir)
        active_agents.release(second, state_dir=state_dir)

    text = out.getvalue()
    assert code == 0
    assert "OLDER-MARK" in text and "NEWER-MARK" not in text


def test_watch_without_an_active_run_exits_with_a_clear_message(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "empty-data"))
    out = io.StringIO()

    with redirect_stdout(out):
        code = cli.main(["watch"])

    assert code == 1
    assert "no active watch run" in out.getvalue()


def test_watch_prunes_old_and_excess_logs_but_never_an_active_one(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    directory = tmp_path / "data" / "watch"
    directory.mkdir(parents=True)
    logs = {
        name: directory / f"{name}.log"
        for name in ("old", "recent", "extra1", "extra2", "active")
    }
    for path in logs.values():
        path.write_text("[faraday: exit=0 duration=0.01]\n", encoding="utf-8")
    for name, days in (("old", 40), ("recent", 1), ("extra1", 2), ("extra2", 3), ("active", 40)):
        stamp = NOW - days * DAY
        os.utime(logs[name], (stamp, stamp))
    state_dir = paths.subdir("state")
    token = active_agents.register(
        "fake", state_dir=state_dir, watch_log=logs["active"], title="still running"
    )
    monkeypatch.setattr("faraday_ops.retention.WATCH_LOG_MAX_FILES", 2)
    try:
        report = cli.retention_mod.run({}, now=NOW, apply=True)
    finally:
        active_agents.release(token, state_dir=state_dir)

    assert set(report["categories"]) == set(cli.retention_mod.DEFAULTS)
    assert report["categories"]["logs"]["skipped"] == ["active: active.log"]
    assert not logs["old"].exists() and not logs["extra2"].exists()
    assert logs["recent"].exists() and logs["extra1"].exists()
    assert logs["active"].exists()
