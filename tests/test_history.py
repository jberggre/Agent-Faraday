"""Prompt history persists across sessions, stays private and is bounded."""
from __future__ import annotations

import os
import stat

from faraday_ops import history, repl


def test_history_round_trips_oldest_first(tmp_path):
    target = tmp_path / "history.txt"

    assert history.record("first line", path=target) is True
    assert history.record("second line", path=target) is True

    assert history.load(path=target) == ["first line", "second line"]


def test_a_repeated_line_is_not_stored_twice(tmp_path):
    target = tmp_path / "history.txt"

    history.record("same thing", path=target)
    history.record("same thing", path=target)
    history.record("a different thing", path=target)
    history.record("same thing", path=target)

    assert history.load(path=target) == ["same thing", "a different thing", "same thing"]


def test_a_multiline_prompt_keeps_each_line(tmp_path):
    target = tmp_path / "history.txt"

    history.record("  first  \n\nsecond\r\n", path=target)

    assert history.load(path=target) == ["first", "second"]


def test_blank_input_writes_nothing(tmp_path):
    target = tmp_path / "history.txt"

    assert history.record("  \n\t ", path=target) is False
    assert not target.exists()


def test_the_file_keeps_only_the_newest_entries(tmp_path, monkeypatch):
    target = tmp_path / "history.txt"
    monkeypatch.setattr(history, "MAX_ENTRIES", 3)

    for number in range(6):
        history.record(f"line {number}", path=target)

    assert history.load(path=target) == ["line 3", "line 4", "line 5"]


def test_the_file_is_private_and_its_directory_is_created(tmp_path):
    target = tmp_path / "harness" / "history.txt"

    history.record("secret-ish prompt", path=target)

    assert target.parent.is_dir()
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_an_unwritable_home_is_empty_and_silent(tmp_path):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("x", encoding="utf-8")
    target = blocked / "history.txt"

    assert history.load(path=target) == []
    assert history.record("anything", path=target) is False


def test_history_lives_under_the_harness_home(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))

    assert history.file_path() == tmp_path / "home" / "history.txt"
    assert history.record("from the console") is True
    assert history.load() == ["from the console"]


def test_attaching_history_loads_it_and_records_what_is_typed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("FARADAY_HOME", str(home))
    history.record("yesterday's question")

    state = repl.ReplState(cfg={})
    repl.attach_history(state)
    assert state.history == ["yesterday's question"]

    repl.handle(state, "/nebula")

    assert history.load()[-1] == "/nebula"


def test_a_state_without_a_history_file_writes_nothing(tmp_path):
    state = repl.ReplState(cfg={})

    repl.handle(state, "/nebula")

    assert state.history_file is None
    assert not history.file_path().exists()
