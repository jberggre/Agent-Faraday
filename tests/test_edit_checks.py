"""An edit that breaks a file says so in the same step."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench import tools

HAS_RUFF = (Path(sys.executable).parent / "ruff").is_file() or shutil.which("ruff")
needs_ruff = pytest.mark.skipif(not HAS_RUFF, reason="ruff is not installed")


def said(tmp_path, name, text, before=""):
    ctx = tools.ToolContext(tmp_path, session.Session(perms="manual"))
    return tools._diagnostics(ctx, tmp_path / name, text, before)


@needs_ruff
def test_an_undefined_name_is_named_with_its_line(tmp_path):
    out = said(tmp_path, "a.py", "x = 1\nprint(y)\n")
    assert "a.py:2:" in out and "`y`" in out


@needs_ruff
def test_one_that_was_there_already_is_not_this_edits_fault(tmp_path):
    out = said(tmp_path, "a.py", "print(y)\nprint(z)\n", before="print(y)\n")
    assert "`z`" in out and "`y`" not in out


@needs_ruff
def test_the_folders_own_ruff_settings_are_not_read(tmp_path):
    (tmp_path / "ruff.toml").write_text('[lint]\nignore = ["F821"]\n')
    assert "`y`" in said(tmp_path, "a.py", "print(y)\n")


def test_without_ruff_there_is_still_an_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(tools.sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr(tools.shutil, "which", lambda _name: None)
    assert said(tmp_path, "a.py", "print(y)\n") == ""
    assert "a.py:1" in said(tmp_path, "a.py", "def f(:\n")


def test_ruff_that_hangs_or_babbles_does_not_stop_an_edit(tmp_path, monkeypatch):
    def hang(*_a, **_k):
        raise tools.subprocess.TimeoutExpired("ruff", 5)

    monkeypatch.setattr(tools.subprocess, "run", hang)
    assert said(tmp_path, "a.py", "print(y)\n") == ""


@pytest.mark.parametrize(
    ("name", "bad", "good"),
    [
        ("a.toml", "x = ", "x = 1"),
        ("a.yaml", "a: [1", "a: !Ref thing\nb: &x [1]\nc: *x"),
        ("a.yml", "a: b: c", "a: 1\n---\nb: 2"),
        ("a.json", "{", "{}"),
        ("a.py", "x = '\0'", "x = 1"),
        ("a.json", "[" * 200_000, "[]"),
        ("a.yaml", "a\x07b", "ok"),
    ],
)
def test_each_kind_of_file(tmp_path, name, bad, good):
    assert name in said(tmp_path, name, bad)
    assert said(tmp_path, name, good) == ""


@needs_ruff
def test_the_write_tool_itself_says_it(tmp_path):
    ctx = tools.ToolContext(tmp_path, session.Session(perms="manual"))
    result = tools._fs_write(ctx, {"path": "a.py", "content": "print(y)\n"})
    assert result.ok and "diagnostics:\na.py:1:" in result.output
