import json
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationError, ConversationIndex


def make_index(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    return ConversationIndex(store, root), root


def write_session(
    root, session_id, *, cwd="/work/alpha", text="fix scheduler", title=""
):
    session.save_session(
        {
            "id": session_id,
            "cwd": cwd,
            "title": title,
            "updated_at": "2026-11-24T00:00:00+00:00",
            "transcript": [
                {"role": "user", "content": text},
                {"role": "assistant", "content": "done"},
            ],
        },
        directory=root,
    )


def test_rebuild_is_idempotent_and_reports_malformed(tmp_path):
    index, root = make_index(tmp_path)
    write_session(root, "fs-aaaaaaaaaaaa", title="Scheduler notes")
    write_session(root, "fs-bbbbbbbbbbbb", cwd="/work/beta", text="beta task")
    (root / "fs-cccccccccccc.json").write_text("{bad", encoding="utf-8")
    first = index.rebuild()
    second = index.rebuild()
    assert first == second
    assert first["indexed"] == 3
    assert index.get("fs-cccccccccccc")["available"] is False


def test_search_by_body_and_cwd(tmp_path):
    index, root = make_index(tmp_path)
    write_session(root, "fs-aaaaaaaaaaaa", text="repair the scheduler")
    write_session(root, "fs-bbbbbbbbbbbb", cwd="/work/beta", text="unrelated")
    index.rebuild()
    assert [row["session_id"] for row in index.search("scheduler")] == [
        "fs-aaaaaaaaaaaa"
    ]
    assert [row["session_id"] for row in index.search("/work/beta")] == [
        "fs-bbbbbbbbbbbb"
    ]


def test_rename_and_tag_persist_to_json(tmp_path):
    index, root = make_index(tmp_path)
    write_session(root, "fs-aaaaaaaaaaaa")
    index.rebuild()
    index.rename("fs-aaaaaaaaaaaa", "New title")
    index.tag("fs-aaaaaaaaaaaa", ["ops", "ops", "urgent"])
    record = session.load_session("fs-aaaaaaaaaaaa", directory=root)
    assert record["title"] == "New title"
    assert record["tags"] == ["ops", "urgent"]
    assert index.search("ops")[0]["title"] == "New title"


def test_export_markdown_and_json(tmp_path):
    index, root = make_index(tmp_path)
    write_session(root, "fs-aaaaaaaaaaaa", title="Export me")
    index.rebuild()
    markdown = index.export("fs-aaaaaaaaaaaa", "md")
    assert markdown["media_type"] == "text/markdown"
    assert "# Export me" in markdown["text"]
    exported = index.export("fs-aaaaaaaaaaaa", "json")
    assert exported["media_type"] == "application/json"
    assert json.loads(exported["text"])["id"] == "fs-aaaaaaaaaaaa"


def test_trash_requires_typed_confirmation_and_never_unlinks(tmp_path):
    index, root = make_index(tmp_path)
    write_session(root, "fs-aaaaaaaaaaaa")
    index.rebuild()
    with pytest.raises(ConversationError, match="typed confirmation"):
        index.trash("fs-aaaaaaaaaaaa", confirm="")
    with pytest.raises(ConversationError, match="typed confirmation"):
        index.trash("fs-aaaaaaaaaaaa", confirm="wrong")
    source = root / "fs-aaaaaaaaaaaa.json"
    assert source.is_file()
    result = index.trash("fs-aaaaaaaaaaaa", confirm="fs-aaaaaaaaaaaa")
    assert not source.exists()
    assert not source.is_dir()
    assert result["trashed_to"].endswith(".json")
    assert Path(result["trashed_to"]).is_file()
    with pytest.raises(ConversationError, match="already trashed"):
        index.trash("fs-aaaaaaaaaaaa", confirm="fs-aaaaaaaaaaaa")


def test_missing_session_is_unavailable(tmp_path):
    index, _root = make_index(tmp_path)
    index.rebuild()
    missing = index.get("fs-aaaaaaaaaaaa")
    assert missing["available"] is False
    assert "not indexed" in missing["detail"]


def test_missing_session_rename_and_export_are_conversation_errors(tmp_path):
    index, _root = make_index(tmp_path)
    with pytest.raises(ConversationError):
        index.rename("fs-bbbbbbbbbbbb", "title")
    with pytest.raises(ConversationError):
        index.export("fs-bbbbbbbbbbbb", "markdown")


def test_search_text_is_bounded(tmp_path):
    index, root = make_index(tmp_path)
    write_session(
        root,
        "fs-aaaaaaaaaaaa",
        text="x" * 5000,
    )
    index.rebuild()
    row = index.search("")[0]
    assert len(row["search_text"]) <= 4000


def test_index_one_session_without_rescanning_the_directory(tmp_path):
    index, root = make_index(tmp_path)
    write_session(root, "fs-aaaaaaaaaaaa", title="Fresh session", text="new work")
    row = index.index("fs-aaaaaaaaaaaa")
    assert row["title"] == "Fresh session"
    assert row["available"] is True
    assert index.search("new work")[0]["session_id"] == "fs-aaaaaaaaaaaa"
    with pytest.raises(ConversationError):
        index.index("fs-bbbbbbbbbbbb")


def test_an_untitled_conversation_is_titled_from_its_first_user_message() -> None:
    from faraday_ops.workbench.conversations import _row

    record = {"transcript": [
        {"role": "system", "content": "ignored"},
        {"role": "user", "content": "  Fix the failing\n  gateway test, please  "},
        {"role": "assistant", "content": "ok"},
    ]}
    assert _row(Path("fs-1.json"), record)["title"] == "Fix the failing gateway test, please"


def test_a_long_first_message_is_clipped_and_an_explicit_title_wins() -> None:
    from faraday_ops.workbench.conversations import _row

    long = {"transcript": [{"role": "user", "content": "x" * 300}]}
    title = _row(Path("fs-2.json"), long)["title"]
    assert len(title) <= 61 and title.endswith("…")
    named = {"title": "Mine", "transcript": [{"role": "user", "content": "hello"}]}
    assert _row(Path("fs-3.json"), named)["title"] == "Mine"
    assert _row(Path("fs-4.json"), {"transcript": []})["title"] == ""
