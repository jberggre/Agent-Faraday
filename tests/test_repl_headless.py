"""`faraday repl --exec/-p`: the answer, one JSON object, or JSON lines."""
from __future__ import annotations

import io
import json

from faraday_ops import cli, repl

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


def test_json_format_is_exactly_one_parseable_object():
    stream = io.StringIO()
    code = repl.run(
        CFG, exec_line="/session", no_tui=True, stream=stream, exec_format="json"
    )
    assert code == 0
    payload = json.loads(stream.getvalue())
    assert payload["ok"] is True
    assert payload["exit"] is False
    assert payload["session_id"]
    assert "output" in payload
    assert payload["streamed"] is False


def test_stream_format_emits_deltas_then_the_final_object(monkeypatch):
    def fake_handle(state, line, on_delta=None, approve=None):
        assert line == "say it"
        if on_delta:
            on_delta("half ")
            on_delta("done")
        return {
            "ok": True,
            "output": "half done",
            "exit": False,
            "session_id": state.session_id,
        }

    monkeypatch.setattr(repl, "handle", fake_handle)
    stream = io.StringIO()
    code = repl.run(
        CFG, exec_line="say it", no_tui=True, stream=stream, exec_format="stream"
    )
    assert code == 0
    events = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    assert [event["type"] for event in events] == ["delta", "delta", "final"]
    assert "".join(event.get("text", "") for event in events) == "half done"
    assert events[-1]["output"] == "half done"
    assert events[-1]["streamed"] is True


def test_text_format_is_still_just_the_answer(monkeypatch):
    monkeypatch.setattr(
        repl,
        "handle",
        lambda state, line, on_delta=None, approve=None: {
            "ok": True,
            "output": "only this",
            "exit": False,
        },
    )
    stream = io.StringIO()
    assert repl.run(CFG, exec_line="hi", no_tui=True, stream=stream) == 0
    assert stream.getvalue() == "only this\n"


def test_a_dash_reads_the_prompt_from_stdin(monkeypatch):
    monkeypatch.setattr(repl, "_read_stdin", lambda: "/session")
    stream = io.StringIO()
    code = repl.run(CFG, exec_line="-", no_tui=True, stream=stream, exec_format="json")
    assert code == 0
    assert json.loads(stream.getvalue())["ok"] is True


def test_failed_line_still_reports_json_and_a_nonzero_status(monkeypatch):
    monkeypatch.setattr(
        repl,
        "handle",
        lambda state, line, on_delta=None, approve=None: {
            "ok": False,
            "output": "refused",
            "exit": False,
        },
    )
    stream = io.StringIO()
    code = repl.run(CFG, exec_line="x", no_tui=True, stream=stream, exec_format="json")
    assert code == 1
    assert json.loads(stream.getvalue())["ok"] is False


def test_cli_accepts_print_and_format_and_rejects_the_ambiguous_forms(capsys):
    parser = cli.build_parser()
    args = parser.parse_args(["repl", "-p", "hi", "--format", "stream"])
    assert (args.print_prompt, args.exec_format) == ("hi", "stream")
    assert parser.parse_args(["repl"]).exec_format == "text"

    conflict = parser.parse_args(["repl", "--exec", "a", "-p", "b"])
    assert cli.cmd_repl(CFG, conflict) == 2
    no_prompt = parser.parse_args(["repl", "--format", "json"])
    assert cli.cmd_repl(CFG, no_prompt) == 2
    errors = capsys.readouterr().err
    assert "not both" in errors
    assert "--format needs" in errors
