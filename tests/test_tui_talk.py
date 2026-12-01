"""In the terminal a line typed during a run answers its question or adds a note."""
from __future__ import annotations

import pytest

pytest.importorskip("textual")

from faraday_ops.tui.app import FaradayConsole


class Gateway:
    def __init__(self):
        self.calls: list[tuple] = []

    def answer(self, *args):
        self.calls.append(("answer", *args))

    def steer(self, *args):
        self.calls.append(("steer", *args))


def console(active="run-1"):
    app = FaradayConsole.__new__(FaradayConsole)
    app.gateway = Gateway()
    app._active_run_id = active
    app._pending_question = None
    app._busy = True
    app._write = lambda *_a, **_k: None
    app._start_talk = lambda fn: fn()
    return app


def test_a_line_during_a_run_is_a_note():
    app = console()
    assert app._talk_to_run("use metric") is True
    assert app.gateway.calls == [("steer", "run-1", "use metric")]


def test_a_line_while_a_question_waits_is_the_answer_once():
    app = console()
    app._pending_question = ("run-1", "q1")
    assert app._talk_to_run("blue") is True
    assert app._talk_to_run("also this") is True
    assert app.gateway.calls == [("answer", "run-1", "q1", "blue"), ("steer", "run-1", "also this")]


def test_a_question_from_an_ended_run_is_dropped():
    app = console(active="run-2")
    app._pending_question = ("run-1", "q1")
    app._talk_to_run("hello")
    assert app.gateway.calls == [("steer", "run-2", "hello")]


@pytest.mark.parametrize(("line", "active"), [("/help", "run-1"), ("hello", "")])
def test_commands_and_idle_lines_are_not_talk(line, active):
    app = console(active=active)
    assert app._talk_to_run(line) is False
    assert app.gateway.calls == []


def test_a_question_is_shown_as_text_not_an_approval_box():
    app = console()
    shown = []
    app._write = lambda text, **_k: shown.append(str(text))
    app._modal_kind = None
    app.push_screen = lambda *_a, **_k: pytest.fail("a question must not open an approval box")
    app._show_run_approval("run-1", {"approval_id": "q1", "kind": "question", "target": "Which?", "arguments": {"choices": ["a", "b"]}})
    assert app._pending_question == ("run-1", "q1")
    assert "Which?" in shown[0] and "a / b" in shown[0]


@pytest.mark.parametrize("status", ["answered", "denied", "expired", "cancelled"])
def test_a_question_settled_elsewhere_stops_taking_the_next_line(status):
    app = console()
    app._pending_question = ("run-1", "q1")
    app._settle_question({"approval_id": "q1", "status": status})
    app._talk_to_run("a note")
    assert app.gateway.calls == [("steer", "run-1", "a note")]


def test_another_approval_settling_keeps_the_question():
    app = console()
    app._pending_question = ("run-1", "q1")
    app._settle_question({"approval_id": "other", "status": "approved"})
    assert app._pending_question == ("run-1", "q1")
