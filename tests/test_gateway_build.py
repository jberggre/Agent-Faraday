"""A Telegram build request is confirmed first, then runs in an isolated worktree."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops import gateway, gateway_build
from test_gateway import Replies, update


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    for name in ("FARADAY_TELEGRAM_TOKEN", "FARADAY_TELEGRAM_OWNER_IDS", "FARADAY_TELEGRAM_OWNER_ID"):
        monkeypatch.delenv(name, raising=False)
    return {
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }


class Started:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, cfg, *, text, chat_id, send, **_kw) -> bool:
        self.calls.append({"text": text, "chat_id": chat_id})
        return True


def _refuse_chat(*_a, **_k):
    raise AssertionError("a build request must not reach the chat model")


def test_a_build_request_is_offered_not_started(cfg: dict):
    sent, started = Replies(), Started()
    out = gateway.handle_update(cfg, update(1, "build me a landing page"), send=sent, ask=_refuse_chat, build=started)
    assert out["action"] == "build_offered" and not started.calls
    assert "Reply yes" in sent.sent[0][1]


def test_yes_starts_the_pending_build_once(cfg: dict):
    sent, started = Replies(), Started()
    gateway.handle_update(cfg, update(1, "build me a landing page"), send=sent, ask=_refuse_chat, build=started)
    out = gateway.handle_update(cfg, update(2, "yes"), send=sent, ask=_refuse_chat, build=started)
    assert out["action"] == "build"
    assert started.calls == [{"text": "build me a landing page", "chat_id": started.calls[0]["chat_id"]}]
    gateway.handle_update(cfg, update(3, "yes"), send=sent, ask=lambda c, p: {"ok": True, "text": "ok"}, build=started)
    assert len(started.calls) == 1  # a second yes has nothing pending


def test_no_cancels_and_other_messages_withdraw_the_offer(cfg: dict):
    sent, started = Replies(), Started()
    chat = lambda c, p: {"ok": True, "text": "fine"}  # noqa: E731
    gateway.handle_update(cfg, update(1, "build me a thing"), send=sent, ask=chat, build=started)
    assert gateway.handle_update(cfg, update(2, "no"), send=sent, ask=chat, build=started)["action"] == "build_cancelled"
    gateway.handle_update(cfg, update(3, "build me a thing"), send=sent, ask=chat, build=started)
    gateway.handle_update(cfg, update(4, "how is the shop?"), send=sent, ask=chat, build=started)
    gateway.handle_update(cfg, update(5, "yes"), send=sent, ask=chat, build=started)
    assert not started.calls


def test_an_old_offer_lapses(cfg: dict):
    sent, started = Replies(), Started()
    chat = lambda c, p: {"ok": True, "text": "fine"}  # noqa: E731
    then = datetime.now(UTC) - timedelta(minutes=gateway_build.PENDING_TTL_S // 60 + 5)
    gateway.handle_update(cfg, update(1, "build me a thing"), send=sent, ask=chat, build=started, now=then)
    gateway.handle_update(cfg, update(2, "yes"), send=sent, ask=chat, build=started)
    assert not started.calls


def test_owner_only_words_still_go_to_the_owner_queue(cfg: dict):
    sent, started = Replies(), Started()
    out = gateway.handle_update(cfg, update(1, "build it and push to main"), send=sent, ask=_refuse_chat, build=started)
    assert out["action"] == "queued" and not started.calls


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "a.txt").write_text("one\n")
    subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "first"], check=True)
    return repo


def test_the_build_runs_in_a_worktree_and_leaves_the_checkout_alone(cfg: dict, tmp_path: Path):
    repo, sent = _repo(tmp_path), Replies()
    seen: dict = {}

    def run(_cfg, text, path):
        seen["path"] = path
        (path / "new.txt").write_text("built\n")
        return {"ok": True, "text": "Built it.", "reason": ""}

    ok = gateway_build.start_build(cfg, text="build x", chat_id=7, send=sent, repo=repo, run=run, background=False)
    assert ok and seen["path"] != repo and (seen["path"] / "new.txt").exists()
    assert not (repo / "new.txt").exists()
    branch = subprocess.run(["git", "-C", str(seen["path"]), "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
    assert branch.startswith(gateway_build.BRANCH_PREFIX)
    body = sent.sent[-1][1]
    assert "Built it." in body and branch in body and "Nothing is committed, merged or pushed" in body
    assert subprocess.run(["git", "-C", str(repo), "status", "--short"], capture_output=True, text=True).stdout.strip() == ""


def test_a_second_build_is_refused_while_one_runs(cfg: dict, tmp_path: Path):
    gateway_build._ACTIVE.add("build")
    try:
        assert not gateway_build.start_build(cfg, text="x", chat_id=1, send=Replies(), repo=tmp_path, run=lambda *a: {}, background=False)
    finally:
        gateway_build._ACTIVE.discard("build")


def test_a_failed_worktree_tells_the_owner(cfg: dict, tmp_path: Path):
    sent = Replies()
    gateway_build.start_build(cfg, text="x", chat_id=1, send=sent, repo=tmp_path / "not-a-repo", run=lambda *a: {}, background=False)
    assert "Nothing was changed" in sent.sent[-1][1]


def test_an_owner_only_request_in_between_withdraws_the_offer(cfg: dict):
    sent, started = Replies(), Started()
    chat = lambda c, p: {"ok": True, "text": "fine"}  # noqa: E731
    gateway.handle_update(cfg, update(1, "build me a thing"), send=sent, ask=chat, build=started)
    gateway.handle_update(cfg, update(2, "please delete the old backups"), send=sent, ask=chat, build=started)
    gateway.handle_update(cfg, update(3, "yes"), send=sent, ask=chat, build=started)
    assert not started.calls


def test_a_sender_who_is_not_an_owner_gets_no_build_offer(cfg: dict):
    sent, started = Replies(), Started()
    asked: list[str] = []
    chat = lambda c, p: asked.append(p) or {"ok": True, "text": "plain reply"}  # noqa: E731
    out = gateway.handle_update(cfg, update(1, "build me a thing", sender=99), send=sent, ask=chat, build=started)
    assert out["action"] == "replied" and "pending_build" not in gateway.load_session(cfg, 7)
    gateway.handle_update(cfg, update(2, "yes", sender=99), send=sent, ask=chat, build=started)
    assert not started.calls


def test_a_thread_that_cannot_start_does_not_block_later_builds(cfg: dict, tmp_path: Path, monkeypatch):
    class Broken:
        def __init__(self, *a, **k) -> None: ...
        def start(self) -> None:
            raise RuntimeError("no threads left")

    monkeypatch.setattr(gateway_build.threading, "Thread", Broken)
    with pytest.raises(RuntimeError):
        gateway_build.start_build(cfg, text="x", chat_id=1, send=Replies(), repo=tmp_path, run=lambda *a: {})
    assert "build" not in gateway_build._ACTIVE


def test_two_builds_in_the_same_second_get_different_branches(cfg: dict, tmp_path: Path):
    repo, sent = _repo(tmp_path), Replies()
    same = datetime(2026, 1, 1, tzinfo=UTC)
    gateway_build.start_build(cfg, text="a", chat_id=1, send=sent, repo=repo, run=lambda c, t, p: {"ok": True, "text": "one"}, background=False, now=same)
    gateway_build.start_build(cfg, text="b", chat_id=1, send=sent, repo=repo, run=lambda c, t, p: {"ok": True, "text": "two"}, background=False, now=same.replace(microsecond=5))
    assert len({m for _, m in sent.sent if "Branch tg-build/" in m}) == 2
