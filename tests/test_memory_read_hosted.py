"""memory_read must not hand the owner's memory to a run a hosted model can see."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

SECRET = "fake-owner-memory-line-for-tests"
HOSTED_SEAT = {"seats": {"chat_providers": {"free-cloud-x": {"allow_hosted": True}}}}
LOCAL_ONLY = {"workbench": {"runtime": {"provider": "ollama"}}}


@pytest.fixture(autouse=True)
def _memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("faraday_ops.memoryfiles.read", lambda name, **kw: SECRET)


def _read(tmp_path: Path, cfg: dict, *, private: bool = False):
    ctx = ToolContext(tmp_path, session.Session(perms="manual"), cfg=cfg, private=private)
    return ToolRegistry().call("memory_read", {}, ctx)


def test_memory_read_refuses_while_a_hosted_seat_is_enabled(tmp_path: Path):
    result = _read(tmp_path, HOSTED_SEAT)

    assert result.ok is False
    assert SECRET not in (result.output or "")


def test_memory_read_works_when_no_hosted_model_is_reachable(tmp_path: Path):
    result = _read(tmp_path, LOCAL_ONLY)

    assert result.ok is True
    assert SECRET in result.output


def test_a_private_run_reads_memory_because_it_never_uses_a_hosted_model(tmp_path: Path):
    result = _read(tmp_path, HOSTED_SEAT, private=True)

    assert result.ok is True
    assert SECRET in result.output
