"""The commitments ledger is a private SQLite file with a small, honest API."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops import commitments, session
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "commitments.db"


def test_schema_has_the_documented_columns(db_path: Path) -> None:
    commitments.add_commitment(db_path, "anything")

    with sqlite3.connect(db_path) as connection:
        columns = {
            row[1]: row for row in connection.execute("PRAGMA table_info(commitments)")
        }

    assert list(columns) == [
        "id",
        "title",
        "detail",
        "due_at",
        "source",
        "status",
        "notified",
        "created_at",
        "closed_at",
    ]
    assert columns["id"][5] == 1
    assert columns["title"][3] == 1
    assert columns["status"][3] == 1
    assert columns["notified"][3] == 1


def test_add_stores_defaults_and_returns_the_row(db_path: Path) -> None:
    row = commitments.add_commitment(db_path, "  Call mum  ")

    assert row["id"].startswith("cm-")
    assert row["title"] == "Call mum"
    assert row["detail"] == ""
    assert row["due_at"] == ""
    assert row["source"] == "chat"
    assert row["status"] == "open"
    assert row["notified"] == 0
    assert row["closed_at"] == ""
    assert datetime.fromisoformat(row["created_at"]).tzinfo is not None


def test_add_keeps_supplied_fields(db_path: Path) -> None:
    row = commitments.add_commitment(
        db_path,
        "Send the invoice",
        due_at="2026-12-01T09:00:00+00:00",
        detail="Attach the PO",
        source="telegram",
    )

    assert row["detail"] == "Attach the PO"
    assert row["due_at"] == "2026-12-01T09:00:00+00:00"
    assert row["source"] == "telegram"


@pytest.mark.parametrize("title", ["", "   ", "\n\t"])
def test_blank_titles_are_refused(db_path: Path, title: str) -> None:
    with pytest.raises(ValueError):
        commitments.add_commitment(db_path, title)

    assert not db_path.exists()


def test_rows_survive_a_fresh_connection(db_path: Path) -> None:
    stored = commitments.add_commitment(db_path, "Persist me")

    assert commitments.list_commitments(db_path) == [stored]


def test_list_defaults_to_open_and_can_include_every_status(db_path: Path) -> None:
    opened = commitments.add_commitment(db_path, "Open")
    finished = commitments.add_commitment(db_path, "Finished")
    dropped = commitments.add_commitment(db_path, "Dropped")
    commitments.resolve_commitment(db_path, finished["id"], status="done")
    commitments.resolve_commitment(db_path, dropped["id"], status="dismissed")

    assert [row["id"] for row in commitments.list_commitments(db_path)] == [
        opened["id"]
    ]
    assert {
        row["id"] for row in commitments.list_commitments(db_path, status=None)
    } == {opened["id"], finished["id"], dropped["id"]}
    assert [
        row["id"] for row in commitments.list_commitments(db_path, status="done")
    ] == [finished["id"]]
    assert [
        row["id"] for row in commitments.list_commitments(db_path, status="dismissed")
    ] == [dropped["id"]]


def test_list_honours_the_limit_and_unknown_status(db_path: Path) -> None:
    for number in range(5):
        commitments.add_commitment(db_path, f"Item {number}")

    assert len(commitments.list_commitments(db_path, limit=2)) == 2
    assert commitments.list_commitments(db_path, limit=0) == []
    assert commitments.list_commitments(db_path, limit=-1) == []
    with pytest.raises(ValueError):
        commitments.list_commitments(db_path, status="waiting")


def test_due_returns_only_open_items_at_or_before_now(db_path: Path) -> None:
    overdue = commitments.add_commitment(
        db_path, "Overdue", due_at=(NOW - timedelta(hours=1)).isoformat()
    )
    exactly_now = commitments.add_commitment(
        db_path, "Now", due_at=NOW.isoformat()
    )
    commitments.add_commitment(
        db_path, "Future", due_at=(NOW + timedelta(hours=1)).isoformat()
    )
    commitments.add_commitment(db_path, "No due date")
    resolved = commitments.add_commitment(
        db_path, "Already done", due_at=(NOW - timedelta(days=1)).isoformat()
    )
    commitments.resolve_commitment(db_path, resolved["id"])

    due = commitments.due_commitments(db_path, now=NOW)

    assert [row["id"] for row in due] == [overdue["id"], exactly_now["id"]]


def test_due_sorts_by_due_time_not_insertion_order(db_path: Path) -> None:
    later = commitments.add_commitment(
        db_path, "Later", due_at=(NOW - timedelta(minutes=1)).isoformat()
    )
    earlier = commitments.add_commitment(
        db_path, "Earlier", due_at=(NOW - timedelta(hours=2)).isoformat()
    )

    assert [row["id"] for row in commitments.due_commitments(db_path, now=NOW)] == [
        earlier["id"],
        later["id"],
    ]


def test_due_handles_zulu_dates_and_naive_now(db_path: Path) -> None:
    zulu = commitments.add_commitment(
        db_path, "Zulu", due_at="2026-11-29T10:00:00Z"
    )
    commitments.add_commitment(db_path, "Still future", due_at="2026-11-29T14:00:00Z")

    due = commitments.due_commitments(
        db_path, now=datetime(2026, 11, 29, 12, 0)
    )

    assert [row["id"] for row in due] == [zulu["id"]]


def test_due_skips_unparseable_due_dates(db_path: Path) -> None:
    commitments.add_commitment(db_path, "Nonsense", due_at="next tuesday")

    assert commitments.due_commitments(db_path, now=NOW) == []


def test_resolve_done_stamps_closed_at(db_path: Path) -> None:
    stored = commitments.add_commitment(db_path, "Finish me")

    resolved = commitments.resolve_commitment(db_path, stored["id"])

    assert resolved["status"] == "done"
    assert resolved["closed_at"]
    assert datetime.fromisoformat(resolved["closed_at"]).tzinfo is not None
    assert commitments.list_commitments(db_path) == []


def test_resolve_dismissed_and_reopen(db_path: Path) -> None:
    stored = commitments.add_commitment(db_path, "Not wanted")

    dismissed = commitments.resolve_commitment(
        db_path, stored["id"], status="dismissed"
    )
    assert dismissed["status"] == "dismissed"

    reopened = commitments.resolve_commitment(
        db_path, stored["id"], status="open"
    )
    assert reopened["status"] == "open"
    assert reopened["closed_at"] == ""


def test_resolve_missing_id_and_bad_status(db_path: Path) -> None:
    stored = commitments.add_commitment(db_path, "Keep me")

    with pytest.raises(KeyError):
        commitments.resolve_commitment(db_path, "cm-missing")
    with pytest.raises(ValueError):
        commitments.resolve_commitment(db_path, stored["id"], status="finished")

    assert commitments.list_commitments(db_path)[0]["status"] == "open"


def test_mark_notified_is_idempotent_and_missing_is_a_no_op(db_path: Path) -> None:
    stored = commitments.add_commitment(db_path, "Tell me")

    assert commitments.mark_notified(db_path, stored["id"]) is None
    assert commitments.mark_notified(db_path, stored["id"]) is None
    assert commitments.mark_notified(db_path, "cm-missing") is None

    rows = commitments.list_commitments(db_path, status=None)
    assert rows[0]["notified"] == 1


def test_a_notified_item_is_still_due(db_path: Path) -> None:
    stored = commitments.add_commitment(
        db_path, "Reminded", due_at=(NOW - timedelta(minutes=5)).isoformat()
    )
    commitments.mark_notified(db_path, stored["id"])

    assert [row["id"] for row in commitments.due_commitments(db_path, now=NOW)] == [
        stored["id"]
    ]


def test_default_path_uses_the_data_directory(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "faraday-data"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data_dir))

    assert commitments.default_db_path() == data_dir / "commitments.db"
    assert commitments.default_db_path({}) == data_dir / "commitments.db"


def _workbench(tmp_path: Path, monkeypatch) -> tuple[ToolRegistry, ToolContext]:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session.Session(perms="manual"), cfg={})
    return ToolRegistry(), ctx


def test_workbench_commitment_add_then_list(tmp_path: Path, monkeypatch) -> None:
    registry, ctx = _workbench(tmp_path, monkeypatch)

    added = registry.call(
        "commitment_add",
        {
            "title": "Send the invoice",
            "due_at": "2026-12-01T09:00:00+00:00",
            "detail": "Attach the PO",
        },
        ctx,
    )

    assert added.ok, added.error
    stored = added.data["commitment"]
    assert stored["title"] == "Send the invoice"
    assert stored["detail"] == "Attach the PO"
    assert stored["source"] == "workbench"
    assert stored["id"] in added.output

    listed = registry.call("commitment_list", {}, ctx)

    assert listed.ok, listed.error
    assert [row["id"] for row in listed.data["commitments"]] == [stored["id"]]
    assert "Send the invoice" in listed.output


def test_workbench_commitment_list_is_read_only_and_filters(tmp_path: Path, monkeypatch) -> None:
    registry, ctx = _workbench(tmp_path, monkeypatch)
    assert registry.spec("commitment_list").kind == "read"
    assert registry.spec("commitment_add").kind == "write"

    opened = registry.call("commitment_add", {"title": "Open one"}, ctx).data["commitment"]
    finished = registry.call("commitment_add", {"title": "Done one"}, ctx).data["commitment"]
    commitments.resolve_commitment(
        commitments.default_db_path(ctx.cfg), finished["id"], status="done"
    )

    default = registry.call("commitment_list", {}, ctx)
    assert [row["id"] for row in default.data["commitments"]] == [opened["id"]]

    everything = registry.call("commitment_list", {"status": "all"}, ctx)
    assert {row["id"] for row in everything.data["commitments"]} == {
        opened["id"],
        finished["id"],
    }

    done = registry.call("commitment_list", {"status": "done", "limit": 5}, ctx)
    assert [row["id"] for row in done.data["commitments"]] == [finished["id"]]

    assert not registry.call("commitment_list", {"status": "waiting"}, ctx).ok


def test_workbench_commitment_add_refuses_a_blank_title(tmp_path: Path, monkeypatch) -> None:
    registry, ctx = _workbench(tmp_path, monkeypatch)

    refused = registry.call("commitment_add", {"title": "   "}, ctx)

    assert not refused.ok
    assert not (tmp_path / "data" / "commitments.db").exists()
