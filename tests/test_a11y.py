from __future__ import annotations

import ast
import json
import subprocess
from types import SimpleNamespace

from faraday_ops import a11y


def test_isolated_accessibility_script_parses_without_running_it():
    ast.parse(a11y._SCRIPT)


def test_identify_uses_isolated_system_python_with_a_short_timeout(tmp_path, monkeypatch):
    del tmp_path
    element = {
        "role": "text",
        "name": "Search",
        "editable": True,
        "password": False,
        "bounds": [10, 20, 200, 30],
    }
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(element), stderr="")

    monkeypatch.setattr(a11y.subprocess, "run", run)
    found = a11y.identify(41, 12, 24)

    assert found == a11y.Element("text", "Search", True, False, (10, 20, 200, 30))
    assert calls[0][0][:2] == ["python3", "-I"]
    assert calls[0][1]["timeout"] <= 2
    assert calls[0][1]["capture_output"] is True


def test_focused_isolated_query_removes_controls_and_bidi(tmp_path, monkeypatch):
    del tmp_path
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        value = {
            "role": "text",
            "name": "Search\u202e\u0007\u200b",
            "editable": True,
            "password": False,
            "bounds": [10, 20, 200, 30],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")

    monkeypatch.setattr(a11y.subprocess, "run", run)
    found = a11y.focused(41)

    assert found == a11y.Element("text", "Search", True, False, (10, 20, 200, 30))
    assert calls[0][0][3] == a11y._SCRIPT
    assert calls[0][0][4] == "focused"
    assert calls[0][1]["timeout"] == 2


def test_password_and_unidentified_elements_are_not_editable(tmp_path, monkeypatch):
    del tmp_path
    values = iter(
        [
            {"role": "password text", "name": "Secret", "editable": True, "password": False, "bounds": [0, 0, 1, 1]},
            {"role": "button", "name": "Submit", "editable": True, "password": False, "bounds": [0, 0, 1, 1]},
            None,
        ]
    )
    monkeypatch.setattr(
        a11y.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout=json.dumps(next(values)), stderr=""
        ),
    )

    assert a11y.identify(41, 1, 1).editable is False
    assert a11y.identify(41, 1, 1).editable is False
    assert a11y.identify(41, 1, 1) is None


def test_a11y_returns_none_on_timeout_or_oversized_output(tmp_path, monkeypatch):
    del tmp_path

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("python3", 2)

    monkeypatch.setattr(a11y.subprocess, "run", timeout)
    assert a11y.focused(41) is None
    monkeypatch.setattr(
        a11y.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="x" * 100_000, stderr=""),
    )
    assert a11y.identify(41, 1, 1) is None


def test_controls_returns_bounded_element_list_from_the_isolated_process(monkeypatch):
    payload = [
        {
            "role": "button",
            "name": "Save\u202e",
            "editable": False,
            "password": False,
            "bounds": [10, 20, 40, 30],
        },
        {
            "role": "password text",
            "name": "Secret",
            "editable": True,
            "password": True,
            "bounds": [20, 60, 80, 20],
        },
    ]
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(a11y.subprocess, "run", run)
    found = a11y.controls(41)

    assert found == [
        a11y.Element("button", "Save", False, False, (10, 20, 40, 30)),
        a11y.Element("password text", "Secret", False, True, (20, 60, 80, 20)),
    ]
    assert calls[0][0][4] == "controls"
    assert calls[0][1]["timeout"] == 2
