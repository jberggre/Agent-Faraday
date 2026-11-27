"""The eye's expression: a small state machine over signals the console has.

The clock is injected, so every transition here is a plain function of activity
and elapsed time rather than a wait on a real timer.
"""

from __future__ import annotations

import pytest

from faraday_ops import mood


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def watch(*, idle_after: float = 10.0, alert_for: float = 3.0):
    clock = Clock()
    return mood.MoodWatch(idle_after=idle_after, alert_for=alert_for, clock=clock), clock


def test_a_turn_moves_from_thinking_to_speaking_to_waiting():
    w, _ = watch()
    assert w.begin_turn() == "thinking"
    assert w.stream() == "speaking"
    assert w.settle() == "listening"


def test_a_write_or_shell_command_is_coding_and_a_read_is_not():
    w, _ = watch()
    assert w.begin_command("write") == "coding"
    assert w.begin_command("shell") == "coding"
    w.settle()
    assert w.begin_command(None) == "listening"


def test_quiet_drifts_to_sleeping_and_input_wakes_it():
    w, clock = watch(idle_after=5.0)
    w.settle()
    clock.advance(4.9)
    assert w.tick() == "listening"
    clock.advance(0.2)
    assert w.tick() == "sleeping"
    assert w.touch() == "listening"
    assert w.mood == "listening"


def test_a_running_turn_never_falls_asleep():
    w, clock = watch(idle_after=5.0)
    w.begin_turn()
    clock.advance(60.0)
    assert w.tick() == "thinking"


def test_manual_selection_holds_until_real_activity():
    w, clock = watch(idle_after=5.0)
    assert w.select("sleeping") == "sleeping"
    clock.advance(60.0)
    assert w.tick() == "sleeping"
    assert w.manual == "sleeping"
    # The next submitted line is real activity and takes the face back.
    assert w.begin_turn() == "thinking"
    assert w.manual == ""


def test_manual_selection_refuses_an_unknown_mood():
    w, _ = watch()
    with pytest.raises(KeyError):
        w.select("smouldering")


def test_an_alert_holds_then_relaxes_to_listening():
    w, clock = watch(alert_for=2.0)
    assert w.alert() == "thermal_alert"
    clock.advance(1.0)
    assert w.tick() == "thermal_alert"
    clock.advance(1.5)
    assert w.tick() == "listening"


def test_an_idle_window_must_be_positive():
    with pytest.raises(ValueError):
        mood.MoodWatch(idle_after=0)
