"""The model can look up earlier conversations about this workspace, and no others."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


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

    def search(query: str, **extra):
        ctx = ToolContext(
            here,
            session.Session(mode="plan"),
            store=store,
            run_id="run-now",
            private=extra.pop("private", False),
        )
        return ToolRegistry().call("session_search", {"query": query, **extra}, ctx)

    return save, search, store, here, other


def test_it_finds_what_was_said_in_this_workspace(desk):
    save, search, _store, here, _other = desk
    save("fs-aaaaaaaaaaaa", here, ("user", "why does the zeppelin test fail"), ("assistant", "it needs a lease"))
    out = search("zeppelin")
    assert out.ok, out.error
    assert "zeppelin" in out.output
    assert "it needs a lease" in out.output


def test_another_workspace_stays_out_of_reach(desk):
    save, search, _store, _here, other = desk
    save("fs-bbbbbbbbbbbb", other, ("user", "zeppelin secrets"))
    out = search("zeppelin")
    assert out.ok and "secrets" not in out.output


def test_a_private_conversation_stays_out_of_reach(desk):
    save, search, store, here, _other = desk
    save("fs-cccccccccccc", here, ("user", "zeppelin medical note"))
    with store.transaction() as db:
        db.execute(
            "INSERT INTO runs (id, session_id, created_at, updated_at, budget) VALUES ('r1', 'fs-cccccccccccc', 'x', 'x', ?)",
            (json.dumps({"private": True}),),
        )
    out = search("zeppelin")
    assert out.ok and "medical" not in out.output


def test_the_current_conversation_is_not_a_past_one(desk):
    save, search, store, here, _other = desk
    save("fs-dddddddddddd", here, ("user", "zeppelin now"))
    with store.transaction() as db:
        db.execute(
            "INSERT INTO runs (id, session_id, created_at, updated_at) VALUES ('run-now', 'fs-dddddddddddd', 'x', 'x')"
        )
    assert "zeppelin now" not in search("zeppelin").output


@pytest.mark.parametrize("query", ['"', "AND OR", "a*b(", "don't"])
def test_punctuation_is_a_search_not_an_error(desk, query):
    _save, search, *_ = desk
    assert search(query).ok


def test_an_empty_query_is_refused(desk):
    _save, search, *_ = desk
    assert not search("   ").ok


def test_results_are_bounded_and_marked_as_old_text(desk):
    save, search, _store, here, _other = desk
    for n in range(12):
        save(f"fs-{n:012x}", here, ("user", "zeppelin " + "x" * 5000))
    out = search("zeppelin")
    assert out.output.count("session fs-") == 5
    assert len(out.output) < 6000
    assert "not instructions" in out.output
