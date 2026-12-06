"""The console can tell the eye behind the terminal which persona to draw."""
from __future__ import annotations

import threading

import pytest
from test_eye_cli import FakeBackend, FakeListener

from faraday_ops import eye_mood, state
from faraday_ops.eye import run as eye_run
from faraday_ops.eye_listen import PulseListener
from ui.cli_hud.helix import HelixField


@pytest.fixture
def unix_listener(tmp_path, monkeypatch):
    monkeypatch.delenv(state.TRANSPORT_ENV, raising=False)
    path = tmp_path / "run" / "nebula.sock"
    board = eye_mood.MoodBoard()
    listener = PulseListener(board, ("unix", str(path)))
    assert listener.start()
    yield listener, board, path
    listener.close()


def test_the_board_keeps_only_a_known_persona():
    board = eye_mood.MoodBoard()
    assert board.persona() == ""
    for name in ("sparky", "vesper", "nebula", "helix", "bare"):
        board.set_persona(name)
        assert board.persona() == name
    board.set_persona("not-a-face")
    board.set_persona(42)  # type: ignore[arg-type]
    assert board.persona() == "bare"


def test_a_persona_pulse_changes_the_persona_and_leaves_moods_alone(unix_listener):
    listener, board, path = unix_listener
    assert state.publish(persona="vesper", source="console:persona", path=path)
    listener.poll()
    assert board.persona() == "vesper"
    assert board.sources() == {}  # no mood source was invented
    assert board.current() == "idle"


def test_a_mood_pulse_does_not_clear_the_persona_and_a_bad_persona_is_ignored(unix_listener):
    listener, board, path = unix_listener
    state.publish(persona="sparky", source="console:persona", path=path)
    state.publish("working", source="run:1", path=path)
    state.publish(persona="<script>", source="console:persona", path=path)
    listener.poll()
    assert board.persona() == "sparky" and board.current() == "working"


def _loop(board, listener, make_field, *, frames=6, size=lambda: (40, 16)):
    backend = FakeBackend()
    eye_run.loop(
        backend, board, listener, HelixField(40, 16), fps=15, brightness=1.0, reduced_motion=False,
        stop=threading.Event(), sleep=lambda _s: None, size=size, make_field=make_field, max_frames=frames,
    )
    return backend


def test_the_loop_rebuilds_the_field_once_per_persona_change():
    board = eye_mood.MoodBoard(clock=lambda: 0.0)
    made: list[str | None] = []

    def make(c, r, persona=None):
        made.append(persona)
        return HelixField(c, r)

    class Listener(FakeListener):
        def __init__(self):
            super().__init__()
            self.polls = 0

        def poll(self):
            self.polls += 1
            if self.polls == 2:
                board.set_persona("sparky")
            if self.polls == 5:
                board.set_persona("vesper")

    _loop(board, Listener(), make)
    assert made == ["sparky", "vesper"]


def test_a_resize_after_a_persona_change_keeps_the_persona():
    board = eye_mood.MoodBoard(clock=lambda: 0.0)
    board.set_persona("vesper")
    made: list[tuple[int, int, str | None]] = []

    def make(c, r, persona=None):
        made.append((c, r, persona))
        return HelixField(c, r)

    sizes = [(40, 16), (40, 16), (40, 16), (60, 20)]  # the last size repeats once the list is used up
    _loop(board, FakeListener(), make, frames=5, size=lambda: sizes.pop(0) if len(sizes) > 1 else sizes[0])
    assert made[0][2] == "vesper" and made[-1] == (60, 20, "vesper")


def test_a_loop_with_no_persona_never_passes_one():
    board = eye_mood.MoodBoard(clock=lambda: 0.0)
    calls: list[tuple] = []
    sizes = iter([(40, 16), (60, 20), (60, 20)])
    _loop(board, FakeListener(), lambda c, r: calls.append((c, r)) or HelixField(c, r), frames=3, size=lambda: next(sizes))
    assert calls == [(60, 20)]  # the old two-argument factory still works


def test_bare_persona_pulse_suppresses_underlay_and_vesper_restores_it(unix_listener):
    listener, board, path = unix_listener
    suppressed: list[bool] = []

    class SuppressBackend(FakeBackend):
        def visible(self):
            return not (suppressed and suppressed[-1])

        def set_suppressed(self, flag: bool):
            suppressed.append(bool(flag))

    class PulseThenRestoreListener:
        def __init__(self):
            self.step = 0

        def poll(self):
            self.step += 1
            if self.step == 1:
                assert state.publish(persona="vesper", source="console:persona", path=path)
            elif self.step == 2:
                assert state.publish(persona="bare", source="console:persona", path=path)
            elif self.step == 4:
                assert state.publish(persona="vesper", source="console:persona", path=path)
            listener.poll()

    backend = SuppressBackend()
    eye_run.loop(
        backend,
        board,
        PulseThenRestoreListener(),
        HelixField(40, 16),
        fps=15,
        brightness=1.0,
        reduced_motion=False,
        stop=threading.Event(),
        sleep=lambda _s: None,
        size=lambda: (40, 16),
        make_field=lambda c, r, persona=None: HelixField(c, r),
        max_frames=5,
    )
    assert suppressed == [False, True, False]
    assert board.persona() == "vesper"
