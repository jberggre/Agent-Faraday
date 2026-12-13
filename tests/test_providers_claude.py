"""Tests for ClaudeCodeAdapter, profile isolation, permission bridge, and conformance."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from faraday_ops.providers_claude import (
    CLAUDE_PROFILES,
    ClaudeAdapterError,
    ClaudeAgentSpec,
    ClaudeCodeAdapter,
    permission_prompt_mcp_config,
    permission_prompt_tool_name,
)
from faraday_ops.providers_conformance import (
    REDACTED,
    AgentProtocol,
    run_conformance_suite,
)

DEMO_API_KEY = "".join(["sk", "-", "ant", "-", "demo", "0123456789abcdef"])
DEMO_OAUTH = "".join(["oauth", "_", "demo", "_", "0123456789abcdef"])
DEMO_SECRET = "".join(["sk", "-", "leak", "-", "0123456789abcdef012345"])

FAKE_CLAUDE = r'''
import json
import os
import subprocess
import sys
import time

scenario = os.environ.get("FAKE_CLAUDE_SCENARIO", "basic")
argv = sys.argv[1:]
resume_id = ""
if "--resume" in argv:
    idx = argv.index("--resume")
    if idx + 1 < len(argv):
        resume_id = argv[idx + 1]

sid = resume_id or "claude-sess-1"

def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

if os.environ.get("FAKE_CLAUDE_DUMP_ARGV"):
    with open(os.environ["FAKE_CLAUDE_DUMP_ARGV"], "w", encoding="utf-8") as fh:
        json.dump(
            {
                "argv": argv,
                "anthropic_api_key": os.environ.get("ANTHROPIC_API_KEY"),
                "oauth_token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                "config_dir": os.environ.get("CLAUDE_CONFIG_DIR"),
            },
            fh,
        )

if scenario == "resume" and resume_id == "missing-session":
    out({"type": "system", "subtype": "init", "session_id": sid})
    out({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "No conversation found with session ID: missing-session", "session_id": sid})
    raise SystemExit(1)

if scenario == "crash":
    out({"type": "system", "subtype": "init", "session_id": sid})
    sys.stderr.write("fatal claude crash: bad state\n")
    sys.stderr.flush()
    raise SystemExit(2)

if scenario == "cancel":
    out({"type": "system", "subtype": "init", "session_id": sid})
    marker = os.environ.get("FAKE_CLAUDE_GRANDCHILD_MARKER")
    if marker:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(str(child.pid))
    time.sleep(60)
    raise SystemExit(0)

if scenario == "timeout":
    out({"type": "system", "subtype": "init", "session_id": sid})
    time.sleep(60)
    raise SystemExit(0)

if scenario == "malformed":
    out({"type": "system", "subtype": "init", "session_id": sid})
    sys.stdout.write("not json noise\n{\"broken\": \n")
    sys.stdout.flush()
    out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "text", "text": "recovered"}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": "recovered", "session_id": sid})
    raise SystemExit(0)

if scenario == "approval":
    out({"type": "system", "subtype": "init", "session_id": sid})
    out({
        "type": "control_request",
        "request_id": "req-1",
        "request": {
            "subtype": "can_use_tool",
            "tool_name": "Bash",
            "input": {"command": "echo approved"},
            "action_kind": "tool_use",
            "summary": "Run Bash command",
        },
    })
    line = sys.stdin.readline()
    resp = json.loads(line)
    behavior = (((resp.get("response") or {}).get("response") or {}).get("behavior"))
    text = f"decision:{behavior}"
    out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "text", "text": text}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": sid})
    raise SystemExit(0)

if scenario == "redaction":
    secret = os.environ.get("FAKE_CLAUDE_SECRET", "")
    out({"type": "system", "subtype": "init", "session_id": sid})
    out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "text", "text": f"token={secret}"}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": f"token={secret}", "session_id": sid})
    raise SystemExit(0)

if scenario == "usage":
    out({"type": "system", "subtype": "init", "session_id": sid})
    out({
        "type": "assistant",
        "session_id": sid,
        "message": {
            "content": [{"type": "text", "text": "counted"}],
            "usage": {"input_tokens": 21, "output_tokens": 9, "cache_read_input_tokens": 4},
        },
    })
    out({
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "counted",
        "session_id": sid,
        "usage": {"input_tokens": 21, "output_tokens": 9, "cache_read_input_tokens": 4},
    })
    raise SystemExit(0)

# basic / resume
out({"type": "system", "subtype": "init", "session_id": sid})
out({"type": "stream_event", "session_id": sid, "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello "}}})
out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "tool_use", "id": "tu-1", "name": "Read", "input": {"file_path": "README.md"}}, {"type": "text", "text": "world"}]}})
out({"type": "source", "session_id": sid, "source_uri": "file:///README.md", "display_name": "README.md", "source_system": "repo"})
out({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Hello world",
    "session_id": sid,
    "usage": {"input_tokens": 10, "output_tokens": 4},
})
'''


def _fake_cmd(tmp_path: Path) -> list[str]:
    script = tmp_path / "fake_claude.py"
    if not script.exists():
        script.write_text(FAKE_CLAUDE, encoding="utf-8")
    return [sys.executable, str(script)]


def _wait_for_file(path: Path, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.05)
    return False


def test_claude_adapter_passes_conformance_suite(tmp_path):
    creds = tmp_path / "creds.json"
    creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": DEMO_OAUTH}}), encoding="utf-8")
    cmd = _fake_cmd(tmp_path)

    def make_adapter(scenario: str) -> ClaudeCodeAdapter:
        if scenario == "unauthenticated":
            return ClaudeCodeAdapter(
                profile="claude_subscription_controlled",
                command=cmd,
                credentials_path=tmp_path / "missing_creds.json",
                require_credentials=True,
            )
        return ClaudeCodeAdapter(
            profile="claude_subscription_controlled",
            command=cmd,
            credentials_path=creds,
            require_credentials=True,
            env={
                "FAKE_CLAUDE_SCENARIO": scenario,
                "FAKE_CLAUDE_SECRET": DEMO_SECRET,
            },
        )

    report = run_conformance_suite(make_adapter, cwd=tmp_path, secret_marker=DEMO_SECRET)
    assert report.passed is True
    assert report.provider == "claude_code"


def test_profile_validation_and_silent_fallback_refused(tmp_path, monkeypatch):
    assert CLAUDE_PROFILES == ("claude_subscription_controlled", "claude_api_isolated")

    with pytest.raises(ClaudeAdapterError, match="invalid Claude profile"):
        ClaudeCodeAdapter(profile="unknown_profile")

    # Subscription profile refuses explicit API key or ANTHROPIC_API_KEY in env
    with pytest.raises(ClaudeAdapterError, match="silent credential fallback"):
        ClaudeCodeAdapter(profile="claude_subscription_controlled", api_key=DEMO_API_KEY)

    with pytest.raises(ClaudeAdapterError, match="silent credential fallback"):
        ClaudeCodeAdapter(
            profile="claude_subscription_controlled",
            env={"ANTHROPIC_API_KEY": DEMO_API_KEY},
        )

    # Ambient ANTHROPIC_API_KEY must not satisfy missing subscription credentials
    monkeypatch.setenv("ANTHROPIC_API_KEY", DEMO_API_KEY)
    sub_missing = ClaudeCodeAdapter(
        profile="claude_subscription_controlled",
        command=_fake_cmd(tmp_path),
        credentials_path=tmp_path / "none.json",
        require_credentials=True,
    )
    assert sub_missing.auth_status().authenticated is False
    with pytest.raises(ClaudeAdapterError, match="silent credential fallback"):
        sub_missing.start_and_run("hi", tmp_path)

    # API isolated profile refuses OAuth tokens and refuses missing API key
    with pytest.raises(ClaudeAdapterError, match="silent credential fallback"):
        ClaudeCodeAdapter(profile="claude_api_isolated", oauth_token=DEMO_OAUTH)

    with pytest.raises(ClaudeAdapterError, match="silent credential fallback"):
        ClaudeCodeAdapter(
            profile="claude_api_isolated",
            env={"CLAUDE_CODE_OAUTH_TOKEN": DEMO_OAUTH},
        )

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    api_missing = ClaudeCodeAdapter(profile="claude_api_isolated", command=_fake_cmd(tmp_path))
    assert api_missing.auth_status().authenticated is False
    with pytest.raises(ClaudeAdapterError, match="claude_api_isolated requires ANTHROPIC_API_KEY"):
        api_missing.start_and_run("hi", tmp_path)


def test_subscription_scrubs_ambient_api_key_and_api_isolated_isolates_config_dir(tmp_path, monkeypatch):
    cmd = _fake_cmd(tmp_path)
    dump_sub = tmp_path / "dump_sub.json"
    creds = tmp_path / "creds.json"
    creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": DEMO_OAUTH}}), encoding="utf-8")

    monkeypatch.setenv("ANTHROPIC_API_KEY", DEMO_API_KEY)
    sub = ClaudeCodeAdapter(
        profile="claude_subscription_controlled",
        command=cmd,
        credentials_path=creds,
        env={"FAKE_CLAUDE_DUMP_ARGV": str(dump_sub)},
    )
    res_sub = sub.start_and_run("inspect", tmp_path)
    assert res_sub.ok is True
    seen_sub = json.loads(dump_sub.read_text(encoding="utf-8"))
    assert seen_sub["anthropic_api_key"] is None
    assert "--dangerously-skip-permissions" not in seen_sub["argv"]
    assert "-p" in seen_sub["argv"]
    assert "--output-format" in seen_sub["argv"]
    assert "stream-json" in seen_sub["argv"]
    assert "--strict-mcp-config" in seen_sub["argv"]

    dump_api = tmp_path / "dump_api.json"
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", DEMO_OAUTH)
    api = ClaudeCodeAdapter(
        profile="claude_api_isolated",
        command=cmd,
        api_key=DEMO_API_KEY,
        env={"FAKE_CLAUDE_DUMP_ARGV": str(dump_api)},
    )
    res_api = api.start_and_run("inspect", tmp_path)
    assert res_api.ok is True
    seen_api = json.loads(dump_api.read_text(encoding="utf-8"))
    assert seen_api["anthropic_api_key"] == DEMO_API_KEY
    assert seen_api["oauth_token"] is None
    assert seen_api["config_dir"]


def test_never_allows_dangerously_skip_permissions_and_builds_mcp_config(tmp_path):
    with pytest.raises(ClaudeAdapterError, match="dangerously-skip-permissions"):
        ClaudeCodeAdapter(
            command=["claude", "--dangerously-skip-permissions"],
        )
    with pytest.raises(ClaudeAdapterError, match="dangerously-skip-permissions"):
        ClaudeCodeAdapter(
            command=["claude"],
            extra_args=["--dangerously-skip-permissions"],
        )

    cfg = permission_prompt_mcp_config(sys.executable, tmp_path / "perm_srv.py")
    assert cfg == ClaudeCodeAdapter.permission_prompt_mcp_config(
        sys.executable, tmp_path / "perm_srv.py"
    )
    assert cfg["mcpServers"]["faraday_permissions"]["command"] == sys.executable
    assert cfg["mcpServers"]["faraday_permissions"]["args"] == [str(tmp_path / "perm_srv.py")]
    tool_name = permission_prompt_tool_name()
    assert tool_name == "mcp__faraday_permissions__permission_prompt"

    dump = tmp_path / "dump_mcp.json"
    adapter = ClaudeCodeAdapter(
        profile="claude_api_isolated",
        command=_fake_cmd(tmp_path),
        api_key=DEMO_API_KEY,
        mcp_config=cfg,
        permission_prompt_tool=tool_name,
        max_turns=3,
        allowed_tools=("Read", "Grep"),
        env={"FAKE_CLAUDE_DUMP_ARGV": str(dump)},
    )
    res = adapter.start_and_run("check", tmp_path)
    assert res.ok is True
    seen = json.loads(dump.read_text(encoding="utf-8"))
    assert "--strict-mcp-config" in seen["argv"]
    assert "--mcp-config" in seen["argv"]
    assert "--permission-prompt-tool" in seen["argv"]
    assert tool_name in seen["argv"]
    assert "--max-turns" in seen["argv"]
    assert "3" in seen["argv"]
    assert "--allowedTools" in seen["argv"]
    assert "Read,Grep" in seen["argv"]


def test_approval_digest_mismatch_fails_closed(tmp_path):
    adapter = ClaudeCodeAdapter(
        profile="claude_api_isolated",
        command=_fake_cmd(tmp_path),
        api_key=DEMO_API_KEY,
        env={"FAKE_CLAUDE_SCENARIO": "approval"},
    )
    res = adapter.start_and_run(
        "run",
        tmp_path,
        approval_fn=lambda _req: {"allowed": True, "action_digest": "0" * 64},
    )
    assert res.ok is True
    assert res.refused == ("Bash",)
    assert "decision:deny" in res.text
    decided = [ev for ev in res.events if ev.type == "approval.decided"]
    assert len(decided) == 1
    assert decided[0].decision == "deny"
    assert decided[0].data["reason"] == "digest_mismatch"

    # Exceptions in approval_fn also fail closed
    def boom(_req):
        raise RuntimeError("bridge unavailable")

    res_err = adapter.start_and_run("run", tmp_path, approval_fn=boom)
    assert res_err.refused == ("Bash",)
    assert "decision:deny" in res_err.text


def test_cancel_stops_process_group_and_grandchildren(tmp_path):
    marker = tmp_path / "grandchild.pid"
    cancel = threading.Event()
    adapter = ClaudeCodeAdapter(
        profile="claude_api_isolated",
        command=_fake_cmd(tmp_path),
        api_key=DEMO_API_KEY,
        env={
            "FAKE_CLAUDE_SCENARIO": "cancel",
            "FAKE_CLAUDE_GRANDCHILD_MARKER": str(marker),
        },
    )

    def _on_event(ev):
        if ev.type == "run.started":
            assert _wait_for_file(marker)
            cancel.set()

    res = adapter.start_and_run("wait", tmp_path, timeout_s=15.0, cancel=cancel, on_event=_on_event)
    assert res.ok is False
    assert res.cancelled is True
    assert marker.exists()
    assert _wait_dead(int(marker.read_text(encoding="utf-8")))


def test_claude_agent_spec_matches_agent_protocol(tmp_path):
    spec = ClaudeAgentSpec(
        name="coder",
        profile="claude_api_isolated",
        command=tuple(_fake_cmd(tmp_path)),
        max_turns=4,
        allowed_tools=("Read",),
    )
    assert isinstance(spec, AgentProtocol)
    adapter = spec.to_adapter(api_key=DEMO_API_KEY)
    assert isinstance(adapter, AgentProtocol)
    assert adapter.probe().provider == "claude_code"
    res = adapter.start_and_run("hi", tmp_path)
    assert res.ok is True
    assert REDACTED not in res.text
