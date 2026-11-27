"""`/undo` and `/rewind` against real files: what the worktree holds afterwards.

Each case reproduces a review finding (C1, C2, C3, C7): a pre-existing file the
checkpoint could not copy, a turn that reverted a file to HEAD, a non-ASCII
name, and a checkpoint store that grew without bound.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import session


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "a.txt").write_text("a head\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "seed")
    return root


def test_undo_never_deletes_a_preexisting_untracked_file_it_could_not_copy(repo: Path) -> None:
    dataset = repo / "dataset.bin"
    dataset.write_bytes(b"\0" * 3_000_000)
    saved = session.checkpoint(repo, label="turn")
    assert saved["ok"] is True
    assert [row["path"] for row in saved["skipped"]] == ["dataset.bin"]

    (repo / "created.txt").write_text("the turn made this\n", encoding="utf-8")
    result = session.undo(repo)

    assert dataset.is_file(), "a file the checkpoint skipped was deleted"
    assert dataset.stat().st_size == 3_000_000
    assert "dataset.bin" not in result["removed"]
    assert [row["path"] for row in result["skipped"]] == ["dataset.bin"]
    assert not (repo / "created.txt").exists()


def test_undo_leaves_a_skipped_symlink_alone(repo: Path) -> None:
    (repo / "link").symlink_to(repo / "a.txt")
    session.checkpoint(repo)
    result = session.undo(repo)
    assert (repo / "link").is_symlink()
    assert "link" not in result["removed"]


def test_undo_never_resets_a_tracked_file_whose_edit_it_could_not_copy(repo: Path) -> None:
    big = repo / "big.txt"
    big.write_text("head\n", encoding="utf-8")
    _git(repo, "add", "big.txt")
    _git(repo, "commit", "-qm", "big")
    big.write_bytes(b"x" * 3_000_000)  # the owner's uncommitted edit, too big to copy
    session.checkpoint(repo)
    session.undo(repo)
    assert big.stat().st_size == 3_000_000


def test_a_turn_that_reverts_a_file_to_head_is_still_restored(repo: Path) -> None:
    target = repo / "a.txt"
    target.write_text("the owner's uncommitted edit\n", encoding="utf-8")
    manifest_id = session.checkpoint(repo)["id"]
    _git(repo, "checkout", "--", "a.txt")  # the turn puts it back to HEAD
    assert target.read_text(encoding="utf-8") == "a head\n"

    manifest = next(m for m in session.list_checkpoints() if m["id"] == manifest_id)
    result = session.restore_checkpoint(repo, manifest)

    assert result["ok"] is True
    assert "a.txt" in result["restored"]
    assert target.read_text(encoding="utf-8") == "the owner's uncommitted edit\n"


def test_undo_also_restores_a_file_reverted_to_head(repo: Path) -> None:
    target = repo / "a.txt"
    target.write_text("mine\n", encoding="utf-8")
    session.checkpoint(repo)
    _git(repo, "checkout", "--", "a.txt")
    assert session.undo(repo)["ok"] is True
    assert target.read_text(encoding="utf-8") == "mine\n"


def test_a_non_ascii_name_round_trips_through_a_checkpoint(repo: Path) -> None:
    cafe = repo / "café.txt"
    cafe.write_text("before the turn\n", encoding="utf-8")
    saved = session.checkpoint(repo)
    assert saved["absent"] == []
    assert saved["files"] == 1

    cafe.write_text("the model rewrote this\n", encoding="utf-8")
    result = session.undo(repo)

    assert result["ok"] is True
    assert "café.txt" in result["restored"]
    assert cafe.read_text(encoding="utf-8") == "before the turn\n"


def test_a_tracked_non_ascii_file_is_reset_and_a_created_one_removed(repo: Path) -> None:
    tracked = repo / "naïve.txt"
    tracked.write_text("head\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "unicode")
    session.checkpoint(repo)
    tracked.write_text("turn\n", encoding="utf-8")
    (repo / "résumé.md").write_text("new\n", encoding="utf-8")
    result = session.undo(repo)
    assert result["ok"] is True
    assert tracked.read_text(encoding="utf-8") == "head\n"
    assert not (repo / "résumé.md").exists()


def test_a_checkpoint_stops_copying_at_its_budget_and_records_the_rest(
    repo: Path, monkeypatch
) -> None:
    monkeypatch.setattr(session, "CHECKPOINT_MAX_FILES", 3)
    for index in range(5):
        (repo / f"u{index}.txt").write_text(f"{index}\n", encoding="utf-8")
    saved = session.checkpoint(repo)
    assert saved["files"] == 3
    over = [row for row in saved["skipped"] if "budget" in row["reason"]]
    assert len(over) == 2


def test_a_checkpoint_stops_copying_at_its_byte_budget(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(session, "CHECKPOINT_MAX_BYTES", 2500)
    for index in range(3):
        (repo / f"k{index}.bin").write_bytes(b"y" * 1000)
    saved = session.checkpoint(repo)
    assert saved["files"] == 2
    assert any("budget" in row["reason"] for row in saved["skipped"])


def test_only_the_newest_checkpoints_are_kept(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(session, "CHECKPOINT_KEEP", 4)
    made = [session.checkpoint(repo, label=f"t{n}")["id"] for n in range(9)]
    kept = [manifest["id"] for manifest in session.list_checkpoints()]
    assert len(kept) == 4
    assert made[-1] in kept
    assert len(list(session.checkpoint_root().iterdir())) == 4


@pytest.mark.parametrize("bad", ["../../etc", "x/../y", "20261126T000000-zzzzzz", "latest"])
def test_undo_refuses_an_id_that_is_not_a_checkpoint_id(repo: Path, bad: str) -> None:
    session.checkpoint(repo)
    result = session.undo(repo, checkpoint_id=bad)
    assert result["ok"] is False
    assert "invalid checkpoint id" in result["reason"]


def test_rewind_proceeds_past_a_skipped_file_the_turn_did_not_touch(repo: Path) -> None:
    from faraday_ops import repl

    cfg = {"offload": {"providers": [], "chain": []}, "daemon": {}}
    state = repl.ReplState(cfg=cfg, cwd=str(repo))
    (repo / "dataset.bin").write_bytes(b"\0" * 3_000_000)
    state.transcript = [{"role": "user", "content": "one"}]
    session.checkpoint(repo, messages=1, session_id=state.session_id)
    (repo / "a.txt").write_text("turn edit\n", encoding="utf-8")
    state.transcript.append({"role": "assistant", "content": "done"})

    outcome = repl.handle(state, "/rewind 1")

    assert outcome["ok"] is True, outcome["output"]
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a head\n"
    assert (repo / "dataset.bin").stat().st_size == 3_000_000


def test_rewind_refuses_when_a_skipped_file_changed(repo: Path) -> None:
    from faraday_ops import repl

    cfg = {"offload": {"providers": [], "chain": []}, "daemon": {}}
    state = repl.ReplState(cfg=cfg, cwd=str(repo))
    big = repo / "dataset.bin"
    big.write_bytes(b"\0" * 3_000_000)
    session.checkpoint(repo, messages=0, session_id=state.session_id)
    big.write_bytes(b"\1" * 3_000_001)

    refused = repl.handle(state, "/rewind 1")

    assert refused["ok"] is False
    assert "dataset.bin" in refused["output"]
    undone = session.undo(repo)
    assert undone["not_restored"] == ["dataset.bin"]


def test_undo_accepts_a_well_formed_id(repo: Path) -> None:
    (repo / "a.txt").write_text("edit\n", encoding="utf-8")
    saved = session.checkpoint(repo)
    (repo / "a.txt").write_text("turn\n", encoding="utf-8")
    assert session.undo(repo, checkpoint_id=saved["id"])["ok"] is True
    assert (repo / "a.txt").read_text(encoding="utf-8") == "edit\n"
