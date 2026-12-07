"""Verify that SQLite connections are closed after use in goals and improve.cycle."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch


class _TrackedConnection:
    def __init__(self, conn: sqlite3.Connection, close_calls: list[bool]) -> None:
        self._conn = conn
        self._close_calls = close_calls

    def __getattr__(self, name: str):
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value) -> None:
        if name in ("_conn", "_close_calls"):
            super().__setattr__(name, value)
        else:
            setattr(self._conn, name, value)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *args):
        return self._conn.__exit__(*args)

    def close(self) -> None:
        self._close_calls.append(True)
        self._conn.close()


def _make_tracker(close_calls: list[bool]):
    original_connect = sqlite3.connect

    def tracking_connect(*args, **kwargs):
        return _TrackedConnection(original_connect(*args, **kwargs), close_calls)

    return tracking_connect


def test_knowledge_rows_closes_connection(tmp_path: Path) -> None:
    """goals._knowledge_rows must close the SQLite connection on success."""
    from faraday_ops import goals

    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE test (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO test (name) VALUES ('hello')")
    conn.commit()
    conn.close()

    close_calls: list[bool] = []
    with (
        patch("faraday_ops.knowledge.resolve_db_path", return_value=db_path),
        patch("sqlite3.connect", side_effect=_make_tracker(close_calls)),
    ):
        rows = goals._knowledge_rows("SELECT * FROM test")
        assert rows is not None and len(rows) == 1
        assert close_calls, "SQLite connection was not closed"


def test_knowledge_rows_closes_connection_on_error(tmp_path: Path) -> None:
    """goals._knowledge_rows must close the SQLite connection even when SQL raises OperationalError."""
    from faraday_ops import goals

    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE test (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.close()

    close_calls: list[bool] = []
    with (
        patch("faraday_ops.knowledge.resolve_db_path", return_value=db_path),
        patch("sqlite3.connect", side_effect=_make_tracker(close_calls)),
    ):
        rows = goals._knowledge_rows("SELECT * FROM nonexistent_table")
        assert rows is None
        assert close_calls, "SQLite connection was not closed on error"


def test_projects_closes_connection(tmp_path: Path) -> None:
    """improve.cycle._projects must close the SQLite connection."""
    from faraday_ops.improve import cycle

    db_path = tmp_path / "workbench.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE projects (path TEXT)")
    conn.execute("INSERT INTO projects (path) VALUES ('/tmp/test')")
    conn.commit()
    conn.close()

    close_calls: list[bool] = []
    with (
        patch("faraday_ops.paths.workbench_db", return_value=db_path),
        patch("sqlite3.connect", side_effect=_make_tracker(close_calls)),
    ):
        projects = cycle._projects({})
        assert len(projects) >= 1
        assert close_calls, "SQLite connection was not closed in _projects"
