"""Lifecycle hooks: firing, blocking, and staying inert when unconfigured.

The hooks here are real `/bin/sh` children in a temp directory, so a test that
says a hook ran is a test that saw its side effect on disk.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

from faraday_ops import hooks, memoryfiles, repl, session

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


def _sh(script: str) -> dict[str, list[str]]:
    return {"command": ["/bin/sh", "-c", script]}


def test_no_hooks_key_is_completely_inert(tmp_path: Path) -> None:
    result = hooks.run(CFG, "pre_turn", {"prompt": "x"}, cwd=tmp_path)
    assert result["ran"] == 0
    assert result["notices"] == []
    assert result["blocked"] is False
    assert result["message"] == ""
    assert hooks.read(CFG) == ({}, [])

    state = repl.ReplState(cfg=CFG)
    assert "hooks" not in repl.handle(state, "/memory set MEMORY.md plain content")


def test_a_failing_pre_turn_hook_refuses_before_a_step_or_a_provider(
    tmp_path: Path, monkeypatch
) -> None:
    def must_not_call(*args, **kwargs):
        raise AssertionError("the provider ran anyway")

    monkeypatch.setattr(repl.offload_mod, "run", must_not_call)
    cfg = {
        **CFG,
        "hooks": {"pre_turn": [_sh("echo no turns today >&2; exit 3")]},
    }
    state = repl.ReplState(cfg=cfg, session=session.Session(provider="alpha"), cwd=str(tmp_path))
    result = repl.handle(state, "hello")
    assert result["ok"] is False
    assert "refused by hook" in result["output"]
    assert "no turns today" in result["output"]
    assert state.transcript == []
    assert state.session.steps == 0


def test_a_post_turn_hook_runs_after_the_answer_with_the_event_and_payload(
    tmp_path: Path, monkeypatch
) -> None:
    marker = tmp_path / "post.json"
    monkeypatch.setattr(
        repl.offload_mod,
        "run",
        lambda cfg, name, prompt, **kwargs: {"ok": True, "stdout": "done"},
    )
    cfg = {
        **CFG,
        "hooks": {
            "post_turn": [_sh(f"cat > {marker}; echo noted")]
        },
    }
    state = repl.ReplState(cfg=cfg, session=session.Session(provider="alpha"), cwd=str(tmp_path))
    outcome = repl.turn(state, "hello")
    assert outcome["ok"] is True
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["event"] == "post_turn"
    assert payload["prompt"] == "hello"
    assert payload["provider"] == "alpha"
    assert payload["ok"] is True
    assert payload["session_id"] == state.session_id
    assert any("noted" in line for line in outcome["hooks"])


def test_a_failing_pre_command_hook_refuses_before_the_handler(tmp_path: Path) -> None:
    marker = tmp_path / "post-ran"
    cfg = {
        **CFG,
        "hooks": {
            "pre_command": [_sh("echo hold on >&2; exit 2")],
            "post_command": [_sh(f"touch {marker}")],
        },
    }
    state = repl.ReplState(cfg=cfg)
    result = repl.handle(state, "/memory set MEMORY.md hooked content")
    assert result["ok"] is False
    assert "hold on" in result["output"]
    assert "hooked content" not in memoryfiles.read("MEMORY.md")
    assert not marker.exists(), "a blocked command must not run its post hook"


def test_a_real_command_runs_both_hooks_and_the_notices_ride_with_the_result(
    tmp_path: Path,
) -> None:
    log = tmp_path / "events.log"
    cfg = {
        **CFG,
        "hooks": {
            "pre_command": [_sh(f"echo pre >> {log}; echo checked")],
            "post_command": [_sh(f"echo post >> {log}; echo audited")],
        },
    }
    state = repl.ReplState(cfg=cfg, session=session.Session(perms="smart"))
    result = repl.handle(state, "/memory set MEMORY.md audited content")
    assert result["ok"] is True
    assert log.read_text(encoding="utf-8").split() == ["pre", "post"]
    joined = "\n".join(result["hooks"])
    assert "[hook pre_command]" in joined
    assert "checked" in joined
    assert "audited" in joined
    assert "audited" not in result["output"], "hook chatter is not the answer"


def test_a_missing_hook_binary_is_a_message_not_a_crash() -> None:
    broken = {"command": ["/nonexistent/faraday-hook-binary"]}
    state = repl.ReplState(cfg={**CFG, "hooks": {"pre_command": [broken]}})
    refused = repl.handle(state, "/memory set MEMORY.md missing hook content")
    assert refused["ok"] is False
    assert "could not start" in refused["output"]
    assert "missing hook content" not in memoryfiles.read("MEMORY.md")

    after = repl.ReplState(cfg={**CFG, "hooks": {"post_command": [broken]}})
    ran = repl.handle(after, "/memory set MEMORY.md post hook content")
    assert ran["ok"] is True, "a post hook cannot fail the command it followed"
    assert "could not start" in "\n".join(ran["hooks"])


def test_a_malformed_hooks_block_is_reported_not_raised(tmp_path: Path) -> None:
    cfg = {**CFG, "hooks": {"pre_turn": "nope", "nonsense": []}}
    result = hooks.run(cfg, "pre_turn", {}, cwd=tmp_path)
    assert result["blocked"] is False
    assert result["message"] == ""
    notices = "\n".join(result["notices"])
    assert "expected a list of hooks" in notices
    assert "unknown event" in notices


def test_a_hook_that_hangs_is_timed_out_and_reported(tmp_path: Path) -> None:
    cfg = {
        **CFG,
        "hooks": {"pre_command": [{"command": ["/bin/sh", "-c", "sleep 5"], "timeout_s": 0.2}]},
    }
    state = repl.ReplState(cfg=cfg)
    result = repl.handle(state, "/memory set MEMORY.md timed out content")
    assert result["ok"] is False
    assert "timed out" in result["output"]
    assert "timed out content" not in memoryfiles.read("MEMORY.md")


def test_the_event_is_in_the_environment_and_the_payload_on_stdin(tmp_path: Path) -> None:
    env = tmp_path / "env.txt"
    body = tmp_path / "payload.json"
    cfg = {
        **CFG,
        "hooks": {"pre_turn": [_sh(f'echo "$FARADAY_HOOK_EVENT" > {env}; cat > {body}')]},
    }
    result = hooks.run(cfg, "pre_turn", {"prompt": "p"}, cwd=tmp_path)
    assert result["blocked"] is False
    assert env.read_text(encoding="utf-8").strip() == "pre_turn"
    assert json.loads(body.read_text(encoding="utf-8"))["prompt"] == "p"


def test_a_scripted_run_keeps_the_answer_clean_and_sends_hooks_to_stderr(capsys) -> None:
    cfg = {**CFG, "hooks": {"post_command": [_sh("echo audited")]}}
    stream = io.StringIO()
    code = repl.run(
        cfg,
        exec_line="/memory set MEMORY.md scripted content",
        exec_format="json",
        no_tui=True,
        stream=stream,
    )
    assert code == 0
    payload = json.loads(stream.getvalue())
    assert "audited" not in payload["output"]
    assert any("audited" in line for line in payload["hooks"])
    assert "audited" in capsys.readouterr().err
