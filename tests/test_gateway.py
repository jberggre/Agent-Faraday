"""Inbound Telegram without a bot: allowlist, dedupe, continuity, owner queue.

Every test injects the transport, the sender and the agent call, so nothing here
opens a socket or loads a model. The properties under test are the ones that
matter for a live bot: a stranger gets no answer, a redelivered update is
answered once, a chat keeps its history across turns, and anything that needs a
person is durable in `needs_owner.jsonl` before the reply is sent.
"""
from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path

import pytest

from faraday_ops import cli, gateway, needs_owner


class FakeTransport:
    """Pages of updates, in order. Records the offsets it was asked for."""

    def __init__(self, pages: list[list[dict]] | None = None) -> None:
        self.pages = list(pages or [])
        self.calls: list[tuple[int, int, int]] = []

    def get_updates(self, offset: int, *, limit: int = 20, timeout_s: int = 0) -> list[dict]:
        self.calls.append((offset, limit, timeout_s))
        return self.pages.pop(0) if self.pages else []


class Replies:
    """A delivering sender that records instead of posting."""

    delivers = True

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    def __call__(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))


def update(
    update_id: int, text: str, *, sender: int = 7, chat: int = 7
) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": sender, "is_bot": False},
            "chat": {"id": chat, "type": "private"},
            "text": text,
        },
    }


def agent(replies: list[str] | None = None):
    """A stand-in for runner.run_agent that records the prompts it receives."""
    prompts: list[str] = []
    scripted = list(replies or [])

    def ask(cfg: dict, prompt: str) -> dict:
        prompts.append(prompt)
        if scripted:
            text = scripted.pop(0)
        else:
            text = f"reply {len(prompts)}"
        return {"ok": True, "text": text, "model": "fake:1", "reason": "", "agent": "dispatcher"}

    return ask, prompts


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FARADAY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_OWNER_IDS", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_OWNER_ID", raising=False)
    return {
        "daemon": {"telegram": {"owner_ids": [7]}},
        # A test must never resolve the machine's real secrets file, and a test
        # must never run the host's health checks to build a prompt.
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }


def test_an_allowlisted_message_gets_one_reply(cfg: dict):
    send = Replies()
    ask, prompts = agent(["the shop is idle; two orders are open"])
    transport = FakeTransport([[update(11, "how is the shop?")]])

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert result["ok"] is True
    assert result["accepted"] == 1
    assert result["rejected"] == 0
    assert [outcome["action"] for outcome in result["outcomes"]] == ["replied"]
    assert send.sent == [(7, "the shop is idle; two orders are open")]
    assert len(prompts) == 1
    assert "how is the shop?" in prompts[0]


def test_a_stranger_is_refused_and_never_reaches_the_agent(cfg: dict):
    send = Replies()
    ask, prompts = agent()
    transport = FakeTransport([[update(12, "pause everything", sender=999)]])

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert result["rejected"] == 1
    assert result["outcomes"][0]["reason"] == "sender_not_allowlisted"
    assert send.sent == []
    assert prompts == []


def test_an_empty_allowlist_refuses_everyone(cfg: dict):
    cfg["daemon"]["telegram"]["owner_ids"] = []
    send = Replies()
    ask, prompts = agent()
    transport = FakeTransport([[update(13, "hello")]])

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert result["rejected"] == 1
    assert result["outcomes"][0]["reason"] == "no_allowlist"
    assert send.sent == []
    assert prompts == []


def test_a_redelivered_update_is_answered_exactly_once(cfg: dict):
    send = Replies()
    ask, prompts = agent(["first answer"])
    redelivered = update(21, "status please")
    transport = FakeTransport([[redelivered], [redelivered]])

    first = gateway.poll_once(cfg, transport, send=send, ask=ask)
    second = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert first["accepted"] == 1
    assert second["accepted"] == 0
    assert second["duplicates"] == 1
    assert second["outcomes"] == [{"update_id": 21, "action": "duplicate"}]
    assert send.sent == [(7, "first answer")]
    assert len(prompts) == 1


def test_session_continuity_carries_the_previous_turn(cfg: dict):
    send = Replies()
    ask, prompts = agent(["four spools are low", "that is the same count as before"])
    transport = FakeTransport(
        [[update(31, "how many spools are low?"), update(32, "is that normal?")]]
    )

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert [outcome["action"] for outcome in result["outcomes"]] == ["replied", "replied"]
    assert "how many spools are low?" in prompts[1]
    assert "four spools are low" in prompts[1]
    assert len(send.sent) == 2

    session = json.loads(gateway.session_path(cfg, 7).read_text(encoding="utf-8"))
    assert [item["role"] for item in session["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert session["agent"] == "dispatcher"
    assert gateway.session_count(cfg) == 1


def test_a_tap_required_message_is_queued_and_not_answered(cfg: dict):
    send = Replies()
    ask, prompts = agent()
    transport = FakeTransport([[update(41, "refund order 12 and email the customer")]])

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    outcome = result["outcomes"][0]
    assert outcome["action"] == "queued"
    assert outcome["matched"] in {"money", "send"}
    assert prompts == []  # the model never sees a money decision
    assert send.sent == [(7, gateway.QUEUED_REPLY)]

    items = needs_owner.open_items(cfg)
    assert len(items) == 1
    assert items[0]["kind"] == "telegram_request"
    assert items[0]["source"] == "telegram:7:41"
    assert "refund order 12" in items[0]["detail"]
    assert outcome["needs_owner"] == items[0]["id"]


def test_an_agent_refusal_is_queued_rather_than_dropped(cfg: dict):
    send = Replies()
    ask, _prompts = agent(["refuse: no measured volume for that part"])
    transport = FakeTransport([[update(42, "what is a fair price for a 40 mm gear?")]])

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    outcome = result["outcomes"][0]
    assert outcome["action"] == "queued"
    assert send.sent == [(7, gateway.FAILED_REPLY)]
    assert needs_owner.open_items(cfg)[0]["kind"] == "telegram_request"


def test_a_slash_command_is_spooled_for_the_daemon(cfg: dict):
    send = Replies()
    ask, prompts = agent()
    transport = FakeTransport([[update(51, "/pause 2h")]])

    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert result["outcomes"][0]["action"] == "command"
    assert send.sent == [(7, gateway.COMMAND_REPLY)]
    assert prompts == []
    spool = gateway.config_mod.data_dir(cfg) / "commands.jsonl"
    rows = [json.loads(line) for line in spool.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["command"] == "pause"
    assert rows[0]["argument"] == "2h"


def test_status_reports_bot_allowlist_last_update_and_sessions(cfg: dict):
    send = Replies()
    ask, _prompts = agent(["ok"])
    gateway.poll_once(
        cfg, FakeTransport([[update(61, "hello")]]), send=send, ask=ask
    )

    payload = gateway.status(cfg, environ={"FARADAY_TELEGRAM_TOKEN": "123:abc"})

    assert payload["bot_configured"] is True
    assert payload["allowlist"]["count"] == 1
    assert payload["allowlist"]["ids"] == [7]
    assert payload["allowlist"]["config"] == [7]
    assert payload["last_update_id"] == 61
    assert payload["sessions"] == 1
    assert payload["needs_owner_open"] == 0
    assert payload["agent"] == "dispatcher"
    assert payload["task"] == "route_request"


def test_status_resolves_the_secrets_file_the_unit_loads(cfg: dict, tmp_path: Path):
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text(
        "FARADAY_TELEGRAM_TOKEN=123:abc\nFARADAY_TELEGRAM_OWNER_ID=99\n", encoding="utf-8"
    )
    cfg["offload"]["secrets_file"] = str(secret_file)

    payload = gateway.status(cfg)

    assert payload["bot_configured"] is True
    assert payload["allowlist"]["ids"] == [7, 99]


def test_a_real_environment_variable_wins_over_the_secrets_file(
    cfg: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text(
        "FARADAY_TELEGRAM_TOKEN=from-file\nFARADAY_TELEGRAM_OWNER_ID=99\n", encoding="utf-8"
    )
    cfg["offload"]["secrets_file"] = str(secret_file)
    monkeypatch.setenv("FARADAY_TELEGRAM_TOKEN", "from-env")

    env = gateway.service_environ(cfg)

    assert env["FARADAY_TELEGRAM_TOKEN"] == "from-env"
    assert env["FARADAY_TELEGRAM_OWNER_ID"] == "99"


def test_dry_run_never_calls_telegram(cfg: dict, capsys: pytest.CaptureFixture[str]):
    printed: list[str] = []

    code = gateway.serve(cfg, dry_run=True, out=printed.append)

    assert code == 0
    payload = json.loads(printed[0])
    assert payload["dry_run"] is True
    assert payload["bot_configured"] is False  # no token in the fixture
    assert "no getUpdates call" in payload["network"]


def test_serve_refuses_without_an_allowlist(cfg: dict):
    cfg["daemon"]["telegram"]["owner_ids"] = []
    printed: list[str] = []

    code = gateway.serve(
        cfg, environ={"FARADAY_TELEGRAM_TOKEN": "123:abc"}, out=printed.append
    )

    assert code == 2
    assert "no allowlist" in printed[0]


def test_the_prompt_carries_measured_facts_and_denies_tool_use(cfg: dict, monkeypatch):
    monkeypatch.setattr(gateway, "live_facts", lambda _cfg: "site: answering; open orders: 2")
    send = Replies()
    ask, prompts = agent(["two orders are open"])

    gateway.poll_once(cfg, FakeTransport([[update(72, "how is the shop?")]]), send=send, ask=ask)

    assert "never claim to have called one" in prompts[0]
    assert "open orders: 2" in prompts[0]


def test_a_long_answer_is_split_into_ordered_chunks(cfg: dict):
    send = Replies()
    long_answer = "\n\n".join(f"paragraph {index} " + "x" * 900 for index in range(8))
    ask, _prompts = agent([long_answer])

    result = gateway.poll_once(
        cfg, FakeTransport([[update(71, "explain everything")]]), send=send, ask=ask
    )

    assert result["outcomes"][0]["action"] == "replied"
    assert result["outcomes"][0]["chunks"] > 1
    assert all(len(chunk) <= gateway.MAX_REPLY_CHARS for _chat, chunk in send.sent)
    rebuilt = "\n".join(chunk for _chat, chunk in send.sent)
    assert rebuilt.replace("\n", "") == long_answer.replace("\n", "")


def test_a_dropped_connection_is_queued_and_the_id_is_still_spent(cfg: dict):
    send = Replies()

    def explode(_cfg: dict, _prompt: str) -> dict:
        raise RuntimeError("the model host vanished")

    transport = FakeTransport([[update(81, "what is queued?")]])
    first = gateway.poll_once(cfg, transport, send=send, ask=explode)

    assert first["outcomes"][0]["action"] == "error"
    assert first["outcomes"][0]["needs_owner"].startswith("no-")
    assert send.sent == [(7, gateway.FAILED_REPLY)]

    # The update id was saved before the turn, so redelivery is not a second turn.
    second = gateway.poll_once(
        cfg, FakeTransport([[update(81, "what is queued?")]]), send=send, ask=explode
    )
    assert second["duplicates"] == 1
    assert len(needs_owner.open_items(cfg)) == 1


def test_a_second_consumer_refuses_to_start(cfg: dict):
    locked, handle = gateway.acquire_lock(gateway.lock_path(cfg))
    assert locked is True
    printed: list[str] = []
    try:
        code = gateway.serve(
            cfg,
            environ={"FARADAY_TELEGRAM_TOKEN": "123:abc"},
            out=printed.append,
        )
    finally:
        gateway.release_lock(handle)

    assert code == 3
    assert "held by another gateway" in printed[0]


class FlakyTransport:
    """One failed poll, then normal service."""

    def __init__(self, error: str, page: list[dict]) -> None:
        self.error = error
        self.page = page
        self.calls = 0

    def get_updates(self, offset: int, *, limit: int = 20, timeout_s: int = 0) -> list[dict]:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError(self.error)
        return list(self.page)


class RefusingTransport:
    def __init__(self, error: str) -> None:
        self.error = error
        self.calls = 0

    def get_updates(self, offset: int, *, limit: int = 20, timeout_s: int = 0) -> list[dict]:
        self.calls += 1
        raise RuntimeError(self.error)


def test_a_transient_poll_failure_is_retried_without_an_outage(cfg: dict):
    send = Replies()
    ask, _prompts = agent(["still here"])
    transport = FlakyTransport(
        "getUpdates failed: <urlopen error [Errno 104] Connection reset by peer>",
        [update(91, "hello")],
    )
    delays: list[float] = []

    code = gateway.serve(
        cfg,
        transport=transport,
        send=send,
        ask=ask,
        environ={"FARADAY_TELEGRAM_TOKEN": "123:abc"},
        sleep=delays.append,
        max_polls=1,
    )

    assert code == 0
    assert delays == [gateway.RETRY_BASE_S]
    assert transport.calls == 2
    assert send.sent == [(7, "still here")]


def test_the_poller_waits_at_most_a_minute_for_flood_control():
    exc = urllib.error.HTTPError(
        "https://example.test",
        429,
        "boom",
        {},
        io.BytesIO(b'{"parameters": {"retry_after": 300}}'),
    )
    assert gateway.MAX_RETRY_AFTER_S == 60.0
    assert gateway.retry_after(exc, cap=gateway.MAX_RETRY_AFTER_S) == 60.0


def test_a_second_consumer_conflict_stops_instead_of_splitting(cfg: dict):
    transport = RefusingTransport("getUpdates failed: HTTP 409")
    delays: list[float] = []

    code = gateway.serve(
        cfg,
        transport=transport,
        send=Replies(),
        ask=agent()[0],
        environ={"FARADAY_TELEGRAM_TOKEN": "123:abc"},
        sleep=delays.append,
    )

    assert code == 3
    assert delays == []
    assert transport.calls == 1


def test_the_cli_reaches_the_gateway(cfg: dict, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["telegram", "status"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["agent"] == "dispatcher"
    assert payload["task"] == "route_request"
    assert "allowlist" in payload


def test_status_reports_the_gateway_process_commit_not_the_cli_checkout(cfg: dict):
    path = gateway.state_path(cfg)
    state = gateway.load_state(path)
    state["commit"] = "abc1234"
    state["started_at"] = "2026-11-25T20:00:00+00:00"
    gateway.save_state(path, state)

    payload = gateway.status(cfg, environ={})

    assert payload["commit"] == "abc1234"
    assert payload["started_at"] == "2026-11-25T20:00:00+00:00"


def test_a_restart_announces_an_interrupted_turn(cfg: dict):
    path = gateway.state_path(cfg)
    state = gateway.load_state(path)
    state["pending_turn"] = {
        "update_id": 12,
        "chat_id": 7,
        "text": "how is the shop?",
        "at": "2026-11-25T00:00:00+00:00",
    }
    gateway.save_state(path, state)
    sent: list[tuple[int, str]] = []

    result = gateway.recover_pending(cfg, send=lambda chat, text: sent.append((chat, text)))

    assert result["pending"] is True
    assert result["notified"] is True
    assert sent and sent[0][0] == 7 and "restarted" in sent[0][1]
    assert "pending_turn" not in gateway.load_state(path)


def test_a_restart_is_silent_when_the_turn_was_answered(cfg: dict):
    session = gateway.load_session(cfg, 7)
    session["messages"] = [
        {"role": "user", "text": "hi", "update_id": 12, "at": "2026-11-25T00:00:00+00:00"},
        {"role": "assistant", "text": "hello", "at": "2026-11-25T00:00:01+00:00"},
    ]
    gateway.save_session(cfg, session)
    path = gateway.state_path(cfg)
    state = gateway.load_state(path)
    state["pending_turn"] = {"update_id": 12, "chat_id": 7, "at": "2026-11-25T00:00:00+00:00"}
    gateway.save_state(path, state)
    sent: list[tuple[int, str]] = []

    result = gateway.recover_pending(cfg, send=lambda chat, text: sent.append((chat, text)))

    assert result["answered"] is True
    assert result["notified"] is False
    assert sent == []
    assert "pending_turn" not in gateway.load_state(path)


def test_a_completed_poll_leaves_no_pending_turn(cfg: dict):
    send = Replies()
    ask, _prompts = agent(["ok"])

    gateway.poll_once(cfg, FakeTransport([[update(31, "hello")]]), send=send, ask=ask)

    assert "pending_turn" not in gateway.load_state(gateway.state_path(cfg))


# -- read-only work requests -------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "The architect was supposedly reviewing the codebase for us though?",
        "Continue to review the codebase and return with results when it's done",
        "investigate why the tests are failing",
        "Can you audit the gateway module?",
    ],
)
def test_requests_to_investigate_the_code_are_work(text: str) -> None:
    assert gateway.is_work_request(text)


@pytest.mark.parametrize("text", ["Status update", "how are sales today?", "what's the weather", "hi"])
def test_ordinary_chat_is_not_work(text: str) -> None:
    assert not gateway.is_work_request(text)


def test_a_work_request_starts_a_run_and_never_asks_the_chat_model(cfg: dict) -> None:
    replies, started, asked = Replies(), [], []
    outcome = gateway.handle_update(
        cfg,
        update(1, "Continue to review the codebase and return with results when it's done"),
        send=replies,
        ask=lambda c, p: asked.append(p) or {"ok": True, "text": "in progress"},
        work=lambda c, **kw: started.append(kw) or True,
    )
    assert outcome["action"] == "work" and asked == []
    assert started[0]["chat_id"] == 7 and "review the codebase" in started[0]["text"]
    assert replies.sent[-1][1] == gateway.STARTED_REPLY
    assert "in progress" not in gateway.STARTED_REPLY


def test_a_second_request_while_a_run_is_active_is_told_so(cfg: dict) -> None:
    replies = Replies()
    outcome = gateway.handle_update(
        cfg, update(2, "review the repo again"), send=replies, work=lambda c, **kw: False
    )
    assert outcome["action"] == "busy" and replies.sent[-1][1] == gateway.BUSY_REPLY


def test_start_work_sends_the_real_result_and_frees_the_chat(cfg: dict) -> None:
    replies = Replies()
    ok = gateway.start_work(
        cfg, text="review it", chat_id=11, send=replies,
        run=lambda c, t: {"ok": True, "text": "3 findings: A, B, C", "reason": ""}, background=False,
    )
    assert ok and replies.sent == [(11, "3 findings: A, B, C")]
    assert 11 not in gateway._ACTIVE_WORK


def test_start_work_reports_a_failed_run_instead_of_going_quiet(cfg: dict) -> None:
    replies = Replies()
    gateway.start_work(
        cfg, text="review it", chat_id=12, send=replies,
        run=lambda c, t: (_ for _ in ()).throw(RuntimeError("gpu busy")), background=False,
    )
    assert "did not produce an answer" in replies.sent[0][1] and "gpu busy" in replies.sent[0][1]
    assert 12 not in gateway._ACTIVE_WORK


def test_start_work_refuses_a_second_run_for_the_same_chat(cfg: dict) -> None:
    gateway._ACTIVE_WORK.add(13)
    try:
        assert gateway.start_work(cfg, text="x", chat_id=13, send=Replies(), run=lambda c, t: {}, background=False) is False
    finally:
        gateway._ACTIVE_WORK.discard(13)


def test_the_chat_prompt_forbids_claiming_progress() -> None:
    prompt = gateway.build_prompt({"messages": []}, "hello")
    assert "never say it is in progress" in prompt
