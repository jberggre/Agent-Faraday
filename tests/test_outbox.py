from __future__ import annotations

import multiprocessing
import http.client
import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops.outbox import Draft, Outbox, SendResult


def draft_data(**changes):
    values = {
        "account": "acct",
        "from_address": "owner@example.com",
        "to": ("first@example.com",),
        "cc": ("copy@example.com",),
        "bcc": ("blind@example.com",),
        "subject": "Hello",
        "body": "Body",
        "in_reply_to": "",
        "references": "",
        "source": "owner",
        "run_id": "",
        "private": False,
    }
    return {**values, **changes}


class AcceptTransport:
    name = "fake"
    can_send = True
    can_draft = False

    def __init__(self):
        self.calls = 0

    def send(self, draft):
        self.calls += 1
        return SendResult(True, "<sent@example.com>", True)

    def save_draft(self, draft):
        raise AssertionError("not used")


def _process_send(path: str, draft_id: str, digest: str, results) -> None:
    class ProcessTransport(AcceptTransport):
        def send(self, draft):
            time.sleep(0.1)
            results.put(f"transport:{draft.id}")
            return SendResult(True, "<sent@example.com>", True)

    result = Outbox(path).send(draft_id, digest, ProcessTransport())
    results.put(result.state)


def test_create_validation_digest_and_private_mode(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(**draft_data(source="model", run_id="run-1", private=True))
    assert isinstance(draft, Draft)
    assert draft.private is True
    assert len(outbox.digest(draft)) == 64
    assert (tmp_path / "outbox.db").stat().st_mode & 0o777 == 0o600

    edited = outbox.edit(draft.id, {"subject": "Changed"})
    assert edited.subject == "Changed"
    assert outbox.digest(edited) != outbox.digest(draft)


@pytest.mark.parametrize(
    "changes",
    [
        {"to": (), "cc": (), "bcc": ()},
        {"to": ("A Person <first@example.com>",)},
        {"to": ("first@example.com\r\nBcc: other@example.com",)},
        {"from_address": "owner@example.com\nBcc: other@example.com"},
        {"cc": ("other@\u200bexample.com",)},
        {"bcc": ("other@\u202eexample.com",)},
        {"subject": "bad\u202eheader"},
        {"subject": "bad\u200bheader"},
        {"in_reply_to": "<x@example.com>\r\nBcc: person@example.com"},
        {"references": "<x@example.com>\u200b"},
        {"subject": "x" * 301},
        {"body": "bad\x00body"},
        {"body": "bad\rbody"},
        {"to": tuple(f"r{i}@example.com" for i in range(21))},
    ],
)
def test_rejects_malformed_headers_recipient_counts_and_body_controls(
    tmp_path: Path, monkeypatch, changes
) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        Outbox(tmp_path / "outbox.db").create(**draft_data(**changes))


def test_recipients_are_merged_and_unicode_domain_has_ascii_display(tmp_path: Path) -> None:
    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(
        **draft_data(to=("first@example.com", "first@example.com"),
                     cc=("other@exämple.com", "first@example.com"), bcc=())
    )
    assert draft.to == ("first@example.com",)
    assert draft.cc == ("other@exämple.com",)
    assert draft.bcc == ()
    assert "xn--" in outbox.display_address(draft.cc[0])


def test_field_size_limits_and_allowed_body_whitespace(tmp_path: Path) -> None:
    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(**draft_data(subject="s" * 300, body="b" * 99_998 + "\n\t"))
    assert len(draft.subject) == 300
    assert len(draft.body) == 100_000
    with pytest.raises(ValueError, match="100000"):
        outbox.create(**draft_data(body="b" * 100_001))
    recipients = tuple(f"person{i}@example.com" for i in range(20))
    assert len(outbox.create(**draft_data(to=recipients, cc=(), bcc=())).to) == 20


def test_send_requires_exact_digest_and_is_one_shot(tmp_path: Path) -> None:
    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(**draft_data())
    transport = AcceptTransport()
    with pytest.raises(ValueError, match="digest"):
        outbox.send(draft.id, "0" * 64, transport)
    assert outbox.get(draft.id).state == "draft"

    sent = outbox.send(draft.id, outbox.digest(draft), transport)
    assert sent.state == "sent"
    assert outbox.send(draft.id, outbox.digest(sent), transport).state == "sent"
    assert transport.calls == 1
    assert outbox.new_recipients(draft) == ()
    different_account = outbox.create(
        **draft_data(account="other-account", to=("first@example.com",), cc=(), bcc=())
    )
    assert outbox.new_recipients(different_account) == ()
    assert [row["result"] for row in outbox.audit()] == ["created", "sent", "created"]
    assert all(set(row) == {"at", "id", "account", "recipients_count", "result"} for row in outbox.audit())


def test_processes_compete_for_send_claim(tmp_path: Path) -> None:
    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(**draft_data())
    context = multiprocessing.get_context("fork")
    results = context.Queue()
    processes = [
        context.Process(
            target=_process_send,
            args=(str(outbox.path), draft.id, outbox.digest(draft), results),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(10)
        assert process.exitcode == 0
    received = [results.get(timeout=2) for _ in range(3)]
    assert received.count(f"transport:{draft.id}") == 1
    assert outbox.get(draft.id).state == "sent"


@pytest.mark.parametrize(
    ("result", "state"),
    [(SendResult(False, "refused", True), "failed"),
     (SendResult(False, "partial acceptance", False), "unknown")],
)
def test_transport_refusal_and_uncertain_acceptance(tmp_path: Path, result, state) -> None:
    class ResultTransport(AcceptTransport):
        def send(self, draft):
            return result

    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(**draft_data())
    failed = outbox.send(draft.id, outbox.digest(draft), ResultTransport())
    assert failed.state == state
    if state == "failed":
        assert outbox.reopen(draft.id).state == "draft"
    else:
        with pytest.raises(ValueError, match="certain failure"):
            outbox.reopen(draft.id)
        again = AcceptTransport()
        assert outbox.send(draft.id, outbox.digest(draft), again).state == "unknown"
        assert again.calls == 0


def test_transport_exception_is_unknown_and_crash_claim_is_unknown(tmp_path: Path) -> None:
    class BrokenTransport(AcceptTransport):
        def send(self, draft):
            raise TimeoutError("no response")

    outbox = Outbox(tmp_path / "outbox.db")
    draft = outbox.create(**draft_data())
    assert outbox.send(draft.id, outbox.digest(draft), BrokenTransport()).state == "unknown"

    orphan = outbox.create(**draft_data(subject="orphan"))
    with outbox._transaction() as connection:
        connection.execute("UPDATE drafts SET state='sending' WHERE id=?", (orphan.id,))
    Outbox(tmp_path / "outbox.db")
    assert outbox.get(orphan.id).state == "unknown"


def test_delete_and_retention_prune_body_only(tmp_path: Path) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    outbox = Outbox(tmp_path / "outbox.db", clock=lambda: now)
    draft = outbox.create(**draft_data())
    sent = outbox.send(draft.id, outbox.digest(draft), AcceptTransport())
    deleted = outbox.delete(sent.id)
    assert deleted.state == "deleted"
    deleted_draft = outbox.delete(
        outbox.create(**draft_data(subject="unsent")).id
    )
    assert deleted_draft.state == "deleted"
    with outbox._transaction() as connection:
        connection.execute(
            "UPDATE drafts SET updated_at=? WHERE id=?",
            ((now - timedelta(days=31)).isoformat(), sent.id),
        )
        connection.execute(
            "UPDATE drafts SET updated_at=? WHERE id=?",
            ((now - timedelta(days=31)).isoformat(), deleted_draft.id),
        )
    assert outbox.prune() == 2
    assert outbox.get(sent.id).body == ""
    assert outbox.get(deleted_draft.id).body == ""


def test_model_mail_draft_is_read_tool_allowed_in_private_and_body_not_returned(
    tmp_path: Path, monkeypatch
) -> None:
    from faraday_ops import session
    from faraday_ops.workbench.tools import ToolContext, ToolRegistry

    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = ToolContext(
        workspace=workspace,
        session=session.Session(),
        private=True,
        run_id="run-1",
    )
    Outbox().add_smtp_account(
        "acct", {"host": "smtp.example.com", "port": 465, "from_address": "owner@example.com"}
    )
    registry = ToolRegistry()
    assert registry.spec("mail_draft").kind == "read"
    result = registry.call(
        "mail_draft",
        {
            "account": "acct",
            "to": ["first@example.com"],
            "subject": "Private",
            "body": "private body",
        },
        ctx,
    )
    assert result.ok
    assert "private body" not in result.output
    assert "draft" in result.output.lower()
    assert "mail_draft" in {item["function"]["name"] for item in registry.tool_definitions(private=True)}


def test_model_draft_limit_is_five_per_run(tmp_path: Path) -> None:
    outbox = Outbox(tmp_path / "outbox.db")
    for index in range(5):
        outbox.create(
            **draft_data(
                source="model",
                run_id="run-1",
                subject=f"Draft {index}",
                private=True,
            )
        )
    with pytest.raises(ValueError, match="at most 5"):
        outbox.create(**draft_data(source="model", run_id="run-1", private=True))
    outbox.create(**draft_data(source="model", run_id="run-2", private=True))


def test_smtp_account_registry_and_cli_parser(monkeypatch, tmp_path: Path) -> None:
    from faraday_ops import cli
    from faraday_ops.outbox import transports

    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    assert cli.build_parser().parse_args(["outbox", "list"]).command == "outbox"
    assert transports() == {}
    store = Outbox()
    store.add_smtp_account(
        "acct", {"host": "smtp.example.com", "port": 465, "from_address": "owner@example.com"}
    )
    assert transports(store)["acct"].can_send is False
    assert transports(store)["acct"].can_draft is False


class _ControlConnection(http.client.HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("localhost", timeout=5)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def _control_request(path: Path, route: str, token: str = "", method: str = "GET", data=None):
    connection = _ControlConnection(path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = json.dumps(data) if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=body, headers=headers)
    response = connection.getresponse()
    result = response.status, response.read().decode("utf-8")
    connection.close()
    return result


def test_owner_routes_protect_outbox_and_reject_stale_digest(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.control import server as control_server

    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server({}, socket_path=socket_path, token_path=token_path)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        draft = server.outbox.create(**draft_data())
        status, _ = _control_request(socket_path, "/v1/outbox")
        assert status == 401
        status, body = _control_request(socket_path, "/v1/outbox", token)
        assert status == 200
        assert json.loads(body)["drafts"][0]["body"] == "Body"
        row = json.loads(body)["drafts"][0]
        assert set(row["delivered"]) == {*row["to"], *row["cc"], *row["bcc"]}
        status, _ = _control_request(
            socket_path, "/v1/outbox", token, "POST", {"id": draft.id}
        )
        assert status == 405

        server.outbox.add_smtp_account(
            "acct",
            {
                "host": "smtp.example.com",
                "port": 465,
                "from_address": "owner@example.com",
            },
            can_send=True,
        )
        status, body = _control_request(
            socket_path,
            "/v1/outbox/send",
            token,
            "POST",
            {"id": draft.id, "digest": "0" * 64},
        )
        assert status == 409
        assert "digest" in json.loads(body)["error"]
        assert server.outbox.get(draft.id).state == "draft"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)



@pytest.mark.parametrize("address", ["a@fa\u00df.example.com", "a@\uff45xample.com", "a@ex\u212aample.com"])
def test_an_address_goes_where_it_says_or_nowhere(tmp_path: Path, address) -> None:
    with pytest.raises(ValueError):
        Outbox(tmp_path / "o.db").create(**draft_data(to=(address,), cc=(), bcc=()))


def test_text_that_reads_backwards_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="reverses"):
        Outbox(tmp_path / "o.db").create(**draft_data(body="pay \u202e001"))


def test_side_files_are_private(tmp_path: Path) -> None:
    outbox = Outbox(tmp_path / "o.db")
    held = outbox._connect()
    held.execute("BEGIN IMMEDIATE")
    held.execute("INSERT INTO sent_recipients VALUES('x')")
    files = list(tmp_path.glob("o.db*"))
    assert len(files) >= 2
    assert {path.stat().st_mode & 0o777 for path in files} == {0o600}
    held.rollback()
    held.close()


def test_a_send_left_by_a_reused_process_number_becomes_unknown(tmp_path: Path) -> None:
    import os
    from datetime import UTC, datetime, timedelta

    outbox = Outbox(tmp_path / "o.db")
    draft = outbox.create(**draft_data())
    with outbox._transaction() as connection:
        connection.execute("UPDATE drafts SET state='sending', sending_pid=? WHERE id=?", (os.getpid(), draft.id))
    Outbox(tmp_path / "o.db")
    assert outbox.get(draft.id).state == "sending"
    Outbox(tmp_path / "o.db", clock=lambda: datetime.now(UTC) + timedelta(minutes=11))
    assert outbox.get(draft.id).state == "unknown"


def test_old_bodies_are_erased_without_being_asked(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    outbox = Outbox(tmp_path / "o.db")
    draft = outbox.create(**draft_data())
    outbox.delete(draft.id)
    Outbox(tmp_path / "o.db", clock=lambda: datetime.now(UTC) + timedelta(days=31))
    assert outbox.get(draft.id).body == ""


def test_no_tool_can_send_read_or_list_mail() -> None:
    from faraday_ops.workbench.tools import ToolRegistry

    names = {d["function"]["name"] for d in ToolRegistry().tool_definitions()}
    assert {n for n in names if "mail" in n or "outbox" in n or "send" in n} == {"mail_draft"}


@pytest.mark.parametrize(
    ("field", "value"),
    [("account", "z"), ("from_address", "z@example.com"), ("to", ("z@example.com",)), ("cc", ("z@example.com",)),
     ("bcc", ("z@example.com",)), ("subject", "z"), ("body", "z"), ("in_reply_to", "<z@z>"), ("references", "<z@z>")],
)
def test_approval_covers_everything_that_leaves(tmp_path: Path, field, value) -> None:
    from dataclasses import replace

    outbox = Outbox(tmp_path / "o.db")
    draft = outbox.create(**draft_data())
    approved = outbox.digest(draft)
    assert outbox.digest(replace(draft, **{field: value})) != approved
    outbox.edit(draft.id, {field: value})
    with pytest.raises(ValueError, match="digest"):
        outbox.send(draft.id, approved, AcceptTransport())
