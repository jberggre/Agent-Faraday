"""The chat can read its own state (owner queue, journal, sent Telegram messages, status) and is told to."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from test_workbench_runtime import make_runtime, wait_for

from faraday_ops import config as config_mod
from faraday_ops import needs_owner, notify, session
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

OPS = ("owner_queue", "journal_tail", "telegram_sent", "ops_status")


def _ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(ws, session.Session(perms="manual"), cfg={})


def _call(name: str, tmp_path: Path, **args):
    return ToolRegistry().call(name, args, _ctx(tmp_path))


def _data() -> Path:
    return config_mod.data_dir({})


def test_the_four_tools_exist_are_reads_and_survive_private_mode():
    registry = ToolRegistry()
    for name in OPS:
        assert registry.spec(name).kind == "read"
    private = {d["function"]["name"] for d in registry.tool_definitions({}, private=True)}
    assert set(OPS) <= private


def test_owner_queue_lists_what_is_waiting_and_says_so_when_nothing_is(tmp_path):
    empty = _call("owner_queue", tmp_path)
    assert empty.ok and "nothing is waiting" in empty.output.lower()
    needs_owner.record({}, title="Decide item:alpha", detail="no value on file", kind="decision", source="queue")
    needs_owner.record({}, title="Allow copilot once", detail="in the App", kind="blocker", source="campaign")
    full = _call("owner_queue", tmp_path)
    assert "Decide item:alpha" in full.output and "Allow copilot once" in full.output and "2" in full.output


def _journal(lines):
    path = _data() / "autonomy.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def test_journal_tail_shows_the_latest_entries_compactly(tmp_path):
    rows = [json.dumps({"action": "queued_for_owner", "at": f"2026-11-29T07:{i:02d}:00+00:00", "job": f"job:{i}", "kind": "needs_value", "detail": "x" * 400}) for i in range(30)]
    _journal(rows[:5] + ["not json"] + rows[5:])
    result = _call("journal_tail", tmp_path, n=5)
    lines = [ln for ln in result.output.splitlines() if ln.startswith("- ")]
    assert len(lines) == 5 and "job:29" in lines[-1] and "job:25" in lines[0]
    assert all(len(ln) < 260 for ln in lines)


def test_journal_tail_says_so_when_there_is_no_journal(tmp_path):
    result = _call("journal_tail", tmp_path)
    assert result.ok and "no journal" in result.output.lower()


def test_n_is_bounded(tmp_path):
    _journal([json.dumps({"action": "a", "at": "t", "job": f"j{i}"}) for i in range(100)])
    assert len([ln for ln in _call("journal_tail", tmp_path, n=9999).output.splitlines() if ln.startswith("- ")]) <= 50


def test_a_sent_telegram_message_is_recorded_and_a_failed_one_is_not(monkeypatch):
    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *a, **k: Reply(b'{"ok": true}'))
    notify.TelegramNotifier("token", "123").send("Decide item:alpha needs a decision")
    log = (_data() / "telegram_sent.jsonl").read_text().splitlines()
    assert len(log) == 1 and "Decide item:alpha needs a decision" in json.loads(log[0])["text"]
    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *a, **k: Reply(b'{"ok": false, "description": "no"}'))
    with pytest.raises(notify.NotifyError):
        notify.TelegramNotifier("token", "123").send("this one was rejected")
    assert len((_data() / "telegram_sent.jsonl").read_text().splitlines()) == 1


def test_a_logging_failure_never_stops_a_message(monkeypatch):
    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b'{"ok": true}'))
    monkeypatch.setattr(config_mod, "data_dir", lambda cfg: (_ for _ in ()).throw(OSError("disk")))

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *a, **k: R(b'{"ok": true}'))
    notify.TelegramNotifier("token", "123").send("still delivered")  # no exception


def test_telegram_sent_reads_the_log_and_is_honest_when_nothing_was_kept(tmp_path):
    none = _call("telegram_sent", tmp_path)
    assert none.ok and "not recorded" in none.output.lower() and "cannot" in none.output.lower()
    path = _data() / "telegram_sent.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"at": f"2026-11-29T0{i}:00:00+00:00", "text": f"message {i}"}) + "\n" for i in range(4)))
    result = _call("telegram_sent", tmp_path, n=2)
    assert "message 3" in result.output and "message 2" in result.output and "message 0" not in result.output


def test_ops_status_reports_without_restarting_or_recording(monkeypatch, tmp_path):
    from faraday_ops import bootcheck

    seen = {}

    def fake(cfg, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "lines": ["Faraday check after restart", "  services   12 of 12 running", "ALL GOOD"]}

    monkeypatch.setattr(bootcheck, "all_good", fake)
    result = _call("ops_status", tmp_path)
    assert "12 of 12 running" in result.output and "ALL GOOD" in result.output
    assert seen.get("restart") is False and seen.get("record") is False


def test_bootcheck_can_report_without_writing_anything(tmp_path):
    from faraday_ops import bootcheck

    class Sys:
        def __call__(self, argv):
            import subprocess

            out = "faraday-control.service enabled enabled\n" if argv[2] == "list-unit-files" else "active\n"
            return subprocess.CompletedProcess(argv, 0, out, "")

    target = tmp_path / "bootcheck.json"
    needs_owner.record({}, title="decoy", detail="", kind="decision", source="other")
    bootcheck.run({}, runner=Sys(), sleeper=lambda _s: None, ollama=lambda: False, gpu=lambda: True,
                  sandbox=lambda: (True, ""), state_path=target, wait_s=0, restart=False, record=False)
    assert not target.exists()
    assert not [i for i in needs_owner.open_items({}) if i.get("source") == "bootcheck"]


def test_the_system_prompt_tells_it_to_use_them_and_to_say_when_it_cannot(tmp_path):
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="done")])
    started = runtime.start(RunRequest("how are the services?", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    system = fake.calls[0]["messages"][0]["content"]
    for needle in ("owner_queue", "journal_tail", "telegram_sent", "ops_status", "I can't see"):
        assert needle in system, needle
    assert "private checklist" in system.lower()


def test_todo_write_is_described_as_a_private_checklist_not_the_owners_list():
    description = ToolRegistry().spec("todo_write").description.lower()
    assert "private checklist" in description and "owner_queue" in description
