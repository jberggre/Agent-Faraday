"""`/rewind` and `--fork`: files and turns together, and a session copied.

Every restore here runs against real files in a throwaway repository, because
the claim under test is what the worktree looks like afterwards, not what a
function returned.
"""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from faraday_ops import cli, repl, session

CFG = {
    "offload": {
        "providers": [
            {
                "name": "alpha",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "one",
                "capabilities": ["code"],
            }
        ],
        "chain": ["alpha"],
    },
    "models": {"roster": {"architect": {"context_tokens": 16384}}},
    "daemon": {},
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "a.txt").write_text("a one\n", encoding="utf-8")
    (root / "b.txt").write_text("b one\n", encoding="utf-8")
    (root / "kept.txt").write_text("kept\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "seed")
    return root


def _turns(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for role, content in pairs:
        messages.append({"role": role, "content": content})
    return messages


def test_rewind_restores_every_class_of_change_and_drops_the_later_turns(repo: Path) -> None:
    state = repl.ReplState(cfg=CFG, cwd=str(repo))
    state.transcript = _turns(("user", "one"), ("assistant", "a"))
    (repo / "a.txt").write_text("a two\n", encoding="utf-8")
    saved = session.checkpoint(
        repo, label="before turn: two", messages=2, session_id=state.session_id
    )
    assert saved["ok"] is True

    state.transcript += _turns(("user", "two"), ("assistant", "b"))
    # What the turn did: change one file, delete another, create a third.
    (repo / "a.txt").write_text("a three\n", encoding="utf-8")
    (repo / "b.txt").unlink()
    (repo / "c.txt").write_text("new\n", encoding="utf-8")

    result = repl.handle(state, "/rewind 1")
    assert result["ok"] is True, result["output"]
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a two\n"
    assert (repo / "b.txt").read_text(encoding="utf-8") == "b one\n"
    assert not (repo / "c.txt").exists()
    assert (repo / "kept.txt").read_text(encoding="utf-8") == "kept\n"
    assert [message["content"] for message in state.transcript] == ["one", "a"]
    assert "2 messages dropped, 2 kept" in result["output"]


def test_a_file_already_deleted_when_the_checkpoint_was_taken_is_deleted_again(
    repo: Path,
) -> None:
    state = repl.ReplState(cfg=CFG, cwd=str(repo))
    (repo / "b.txt").unlink()
    saved = session.checkpoint(repo, messages=0, session_id=state.session_id)
    assert "b.txt" in saved["absent"]

    (repo / "b.txt").write_text("resurrected\n", encoding="utf-8")
    (repo / "a.txt").write_text("a two\n", encoding="utf-8")

    outcome = session.restore_checkpoint(
        repo, session.session_checkpoints(state.session_id)[0]
    )
    assert outcome["ok"] is True, outcome
    assert not (repo / "b.txt").exists()
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a one\n"


def test_bare_rewind_lists_and_a_bad_target_is_refused_without_moving_anything(
    repo: Path,
) -> None:
    state = repl.ReplState(cfg=CFG, cwd=str(repo))
    state.transcript = _turns(("user", "one"))
    (repo / "a.txt").write_text("a two\n", encoding="utf-8")
    saved = session.checkpoint(repo, label="before turn: one", messages=1, session_id=state.session_id)
    (repo / "a.txt").write_text("a three\n", encoding="utf-8")
    before = (repo / "a.txt").read_text(encoding="utf-8")

    listed = repl.handle(state, "/rewind")
    assert listed["ok"] is True
    assert saved["id"] in listed["output"]
    assert "keeps 1 message" in listed["output"]
    assert "newest first" in listed["output"]

    for bad in ("2", "0", "cp-1999", "1 2"):
        refused = repl.handle(state, f"/rewind {bad}")
        assert refused["ok"] is False, bad
        assert "checkpoint" in refused["output"], bad
        assert (repo / "a.txt").read_text(encoding="utf-8") == before, bad


def test_another_sessions_checkpoint_is_not_offered(repo: Path) -> None:
    state = repl.ReplState(cfg=CFG, cwd=str(repo))
    session.checkpoint(repo, messages=0, session_id="fs-aaaaaaaaaaaa")
    listed = repl.handle(state, "/rewind")
    assert "no checkpoints for this session" in listed["output"]
    assert repl.handle(state, "/rewind 1")["ok"] is False


def test_plan_mode_refuses_the_rewind_but_still_lists(repo: Path) -> None:
    state = repl.ReplState(cfg=CFG, session=session.Session(mode="plan"), cwd=str(repo))
    state.transcript = _turns(("user", "one"))
    (repo / "a.txt").write_text("a two\n", encoding="utf-8")
    session.checkpoint(repo, messages=1, session_id=state.session_id)
    (repo / "a.txt").write_text("a three\n", encoding="utf-8")

    refused = repl.handle(state, "/rewind 1")
    assert refused["ok"] is False
    assert "plan mode" in refused["output"]
    assert refused["policy"]["rule"] == "mode.plan"
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a three\n"
    assert state.transcript
    assert repl.handle(state, "/rewind")["ok"] is True


def test_a_path_the_checkpoint_could_not_copy_refuses_the_rewind(
    repo: Path, monkeypatch
) -> None:
    monkeypatch.setattr(session, "MAX_STORED_BYTES", 4)
    state = repl.ReplState(cfg=CFG, cwd=str(repo))
    (repo / "a.txt").write_text("a two\n", encoding="utf-8")
    saved = session.checkpoint(repo, messages=0, session_id=state.session_id)
    assert saved["skipped"], "a 6-byte edit should not fit a 4-byte copy limit"
    (repo / "a.txt").write_text("a three\n", encoding="utf-8")

    refused = repl.handle(state, "/rewind 1")
    assert refused["ok"] is False
    assert "could not copy" in refused["output"]
    assert "a.txt" in refused["output"]
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a three\n"


def test_a_checkpoint_older_than_a_compaction_is_refused(repo: Path) -> None:
    state = repl.ReplState(cfg=CFG, cwd=str(repo))
    state.transcript = _turns(("user", "one"))
    session.checkpoint(repo, messages=6, session_id=state.session_id)
    (repo / "a.txt").write_text("a two\n", encoding="utf-8")

    refused = repl.handle(state, "/rewind 1")
    assert refused["ok"] is False
    assert "compacted" in refused["output"]
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a two\n"


def test_a_turn_checkpoints_before_its_first_message(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        repl.offload_mod,
        "run",
        lambda cfg, name, prompt, **kwargs: {"ok": True, "stdout": "done"},
    )
    monkeypatch.setattr(
        repl.router_mod,
        "route",
        lambda cfg, need=(), **kw: "mock_provider",
    )
    state = repl.ReplState(cfg={**CFG, "offload": {"providers": [], "console_default": "auto"}}, cwd=str(repo))
    outcome = repl.turn(state, "hello")
    assert outcome["ok"] is True
    checkpoints = session.session_checkpoints(state.session_id)
    assert checkpoints, "a turn must leave a checkpoint to rewind to"
    assert checkpoints[0]["messages"] == 0
    assert checkpoints[0]["label"].startswith("before turn:")


def test_fork_copies_the_transcript_and_rules_and_leaves_the_source_alone() -> None:
    original = repl.ReplState(
        cfg=CFG,
        session=session.Session(perms="manual", allow=["shell:git"], deny=["write:/etc"]),
        transcript=_turns(("user", "one"), ("assistant", "a")),
    )
    repl.handle(original, "/allow write:docs/")

    forked = session.fork_session(original.session_id)
    assert forked["id"] != original.session_id
    assert forked["messages"] == 2

    source = session.load_session(original.session_id)
    copy = session.load_session(forked["id"])
    assert copy["transcript"] == source["transcript"]
    assert copy["rules"] == {
        "allow": ["shell:git", "write:docs/"],
        "deny": ["write:/etc"],
    }
    assert copy["forked_from"] == original.session_id
    assert source["id"] == original.session_id
    assert "forked_from" not in source

    # Both are resumable, and a change in the fork does not follow the source.
    forked_state = repl.load_state(CFG, forked["id"])
    assert forked_state.session.allow == ["shell:git", "write:docs/"]
    assert forked_state.forked_from == original.session_id
    assert repl.load_state(CFG, original.session_id).session.deny == ["write:/etc"]
    repl.handle(forked_state, "/allow shell:ls")
    assert session.load_session(original.session_id)["rules"]["allow"] == [
        "shell:git",
        "write:docs/",
    ]


def test_forking_an_unknown_or_malformed_id_fails_loudly(capsys) -> None:
    with pytest.raises(session.SessionError):
        session.fork_session("fs-000000000000")
    with pytest.raises(session.SessionError):
        session.fork_session("not-an-id")

    stream = io.StringIO()
    code = repl.run(
        CFG,
        exec_line="/session",
        exec_format="json",
        no_tui=True,
        stream=stream,
        fork="fs-000000000000",
    )
    assert code == 1
    assert "no session" in capsys.readouterr().err


def test_the_cli_fork_reports_the_new_id_and_is_resumable(capsys) -> None:
    source = repl.ReplState(cfg=CFG, transcript=_turns(("user", "one")))
    repl.handle(source, "/session")
    stream = io.StringIO()
    code = repl.run(
        CFG,
        exec_line="/session",
        exec_format="json",
        no_tui=True,
        stream=stream,
        fork=source.session_id,
    )
    assert code == 0
    payload = json.loads(stream.getvalue())
    reported = json.loads(payload["output"])
    assert reported["id"] != source.session_id
    assert reported["forked_from"] == source.session_id
    assert reported["turns"] == 1
    assert f"forked {source.session_id} -> {reported['id']}" in capsys.readouterr().err

    # Resume the fork twice: the second save must not drop what the first read.
    for _ in range(2):
        again = io.StringIO()
        assert (
            repl.run(
                CFG,
                exec_line="/session",
                exec_format="json",
                no_tui=True,
                stream=again,
                resume_id=reported["id"],
            )
            == 0
        )
        resumed = json.loads(json.loads(again.getvalue())["output"])
        assert resumed["id"] == reported["id"]
        assert resumed["forked_from"] == source.session_id
    assert session.load_session(reported["id"])["forked_from"] == source.session_id
    assert session.load_session(source.session_id)["transcript"] == [
        {"role": "user", "content": "one"}
    ]


def test_a_bare_fork_copies_the_most_recent_session() -> None:
    source = repl.ReplState(cfg=CFG, transcript=_turns(("user", "one")))
    repl.handle(source, "/session")
    forked = session.fork_session("latest")
    assert forked["source"] == source.session_id
    assert forked["id"] != source.session_id
    assert session.load_session(forked["id"])["transcript"] == [
        {"role": "user", "content": "one"}
    ]


def test_resume_and_fork_are_mutually_exclusive() -> None:
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["repl", "--fork", "fs-000000000000", "--resume"])
    forked = parser.parse_args(["repl", "--fork"])
    assert forked.fork == "latest"
    assert forked.resume is None
