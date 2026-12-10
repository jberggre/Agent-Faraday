"""session_search must not hand earlier conversations to a run a hosted model can see."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

HOSTED_SEAT = {"seats": {"chat_providers": {"free-cloud-x": {"allow_hosted": True}}}}
LOCAL_ONLY = {"workbench": {"runtime": {"provider": "ollama"}}}


@pytest.fixture
def desk(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    here, other = tmp_path / "here", tmp_path / "other"
    here.mkdir()
    other.mkdir()
    store = WorkbenchStore(tmp_path / "wb.db")
    store.migrate()
    from faraday_ops import paths

    def save(sid: str, cwd: Path, *texts: tuple[str, str]) -> None:
        session.save_session(
            {
                "id": sid,
                "cwd": str(cwd),
                "updated_at": "2026-11-30T00:00:00+00:00",
                "transcript": [{"role": r, "content": t} for r, t in texts],
            },
            directory=paths.sessions_dir(),
        )

    def search(query: str, *, cfg: dict, private: bool = False):
        ctx = ToolContext(
            here,
            session.Session(mode="plan"),
            store=store,
            run_id="run-now",
            private=private,
            cfg=cfg,
        )
        return ToolRegistry().call("session_search", {"query": query}, ctx)

    return save, search, store, here, other


def test_session_search_refuses_while_a_hosted_seat_is_enabled(desk):
    save, search, _store, here, _other = desk
    save("fs-aaaaaaaaaaaa", here, ("user", "zeppelin test"), ("assistant", "it needs a lease"))
    out = search("zeppelin", cfg=HOSTED_SEAT, private=False)
    assert out.ok is False
    assert "zeppelin" not in (out.output or "")
    assert "it needs a lease" not in (out.output or "")


def test_session_search_works_when_no_hosted_model_is_reachable(desk):
    save, search, _store, here, _other = desk
    save("fs-bbbbbbbbbbbb", here, ("user", "zeppelin test"), ("assistant", "it needs a lease"))
    out = search("zeppelin", cfg=LOCAL_ONLY)
    assert out.ok is True
    assert "it needs a lease" in out.output


def test_a_private_run_may_search_its_workspace_history(desk):
    save, search, _store, here, _other = desk
    save("fs-cccccccccccc", here, ("user", "zeppelin test"), ("assistant", "it needs a lease"))
    out = search("zeppelin", cfg=HOSTED_SEAT, private=True)
    assert out.ok is True
    assert "it needs a lease" in out.output