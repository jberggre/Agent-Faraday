"""The probe that tells a test whether this filesystem stores names that are not UTF-8."""
from __future__ import annotations

import errno
import os

from tests.fs_names import accepts_non_utf8_names, ignores_case


def test_the_probe_leaves_nothing_behind(tmp_path):
    assert accepts_non_utf8_names(tmp_path) in (True, False)
    assert os.listdir(tmp_path) == []


def test_a_filesystem_that_stores_the_name_is_reported_as_accepting(tmp_path, monkeypatch):
    removed = []
    monkeypatch.setattr(os, "open", lambda path, flags, mode=0o777: 7)
    monkeypatch.setattr(os, "close", lambda fd: None)
    monkeypatch.setattr(os, "unlink", removed.append)
    assert accepts_non_utf8_names(tmp_path) is True
    assert removed == [os.fsencode(tmp_path) + b"/fs-probe-\xe9"]


def test_a_filesystem_that_refuses_the_name_is_reported(tmp_path, monkeypatch):
    def refuse(path, flags, mode=0o777):
        raise OSError(errno.EILSEQ, "Illegal byte sequence")

    monkeypatch.setattr(os, "open", refuse)
    assert accepts_non_utf8_names(tmp_path) is False


def test_the_case_probe_answers_and_leaves_nothing_behind(tmp_path):
    assert ignores_case(tmp_path) in (True, False)
    assert os.listdir(tmp_path) == []
