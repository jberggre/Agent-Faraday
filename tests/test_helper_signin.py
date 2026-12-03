"""Signing in to a helper from the App: a terminal runs the tool's own sign-in; a check confirms it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from faraday_ops import offload
from faraday_ops.workbench import helper_signin


def _provider(name: str, binary: str, *, blocked: str = "", hint: str = "") -> SimpleNamespace:
    return SimpleNamespace(name=name, binary=binary, blocked_reason=blocked, login_hint=hint, mode="batch")


@pytest.fixture
def helpers(monkeypatch):
    table = {
        "gemini": _provider("gemini", "gemini", hint="run gemini once"),
        "freebuff": _provider("freebuff", "freebuff", blocked="terms forbid automation"),
        "gone": _provider("gone", "no-such-binary"),
    }
    monkeypatch.setattr(offload, "providers", lambda cfg: table)
    return table


def _which(installed: set[str]):
    return lambda binary: f"/usr/bin/{binary}" if binary in installed else None


def test_sign_in_opens_a_terminal_running_only_the_configured_tool(helpers):
    launched: list[list[str]] = []
    result = helper_signin.open_signin(
        {},
        "gemini",
        which=_which({"gemini", "gnome-terminal"}),
        popen=lambda argv, **kw: launched.append(list(argv)),
        env={"DISPLAY": ":1", "HOME": "/home/x", "PATH": "/usr/bin"},
    )
    assert result["opened"] is True
    assert launched == [["/usr/bin/gnome-terminal", "--", "/usr/bin/gemini"]]
    assert result["command"] == "gemini"
    assert result["hint"] == "run gemini once"


def test_without_a_desktop_it_gives_the_command_instead(helpers):
    launched: list[Any] = []
    result = helper_signin.open_signin(
        {}, "gemini", which=_which({"gemini", "gnome-terminal"}),
        popen=lambda argv, **kw: launched.append(argv), env={"HOME": "/home/x"},
    )
    assert result["opened"] is False
    assert result["command"] == "gemini"
    assert launched == []


@pytest.mark.parametrize(
    ("name", "words"),
    [("freebuff", "terms forbid automation"), ("gone", "not installed"), ("nobody", "not a helper")],
)
def test_blocked_missing_and_unknown_helpers_are_never_launched(helpers, name, words):
    launched: list[Any] = []
    with pytest.raises(helper_signin.SigninError, match=words):
        helper_signin.open_signin(
            {}, name, which=_which({"gemini", "gnome-terminal", "freebuff"}),
            popen=lambda argv, **kw: launched.append(argv), env={"DISPLAY": ":1"},
        )
    assert launched == []


def test_a_check_asks_one_tiny_question_in_an_empty_folder(helpers, monkeypatch, tmp_path):
    seen: dict[str, Any] = {}

    def fake_run(cfg, name, prompt, **kw):
        seen.update(name=name, prompt=prompt, cwd=kw.get("cwd"), roots=cfg["offload"]["cwd_roots"])
        assert Path(kw["cwd"]).is_dir() and not any(Path(kw["cwd"]).iterdir())
        return {"ok": True, "stdout": "OK"}

    monkeypatch.setattr(offload, "run", fake_run)
    monkeypatch.setattr(offload, "helper_states", lambda cfg: [{"name": "gemini", "state": "ready", "reason": "ready"}])
    result = helper_signin.check({}, "gemini", which=_which({"gemini"}))
    assert result == {"ok": True, "name": "gemini", "state": "ready", "reason": "ready"}
    assert seen["name"] == "gemini"
    assert "OK" in seen["prompt"]
    assert seen["roots"] == [seen["cwd"]]
    assert not Path(seen["cwd"]).exists()  # the folder is removed afterwards


def test_a_failed_check_says_why(helpers, monkeypatch):
    monkeypatch.setattr(offload, "run", lambda cfg, name, prompt, **kw: {"ok": False, "reason": "needs sign-in: run gemini"})
    monkeypatch.setattr(
        offload, "helper_states", lambda cfg: [{"name": "gemini", "state": "needs_sign_in", "reason": "needs sign-in (gemini)"}]
    )
    result = helper_signin.check({}, "gemini", which=_which({"gemini"}))
    assert result["ok"] is False
    assert result["state"] == "needs_sign_in"
    assert "needs sign-in" in result["reason"]
