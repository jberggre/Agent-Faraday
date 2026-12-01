"""Defects found reviewing the ACP client."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import acp_client, cli

HEAD = "import json,sys,time,os,subprocess\ndef out(**m): print(json.dumps({'jsonrpc':'2.0',**m}),flush=True)\n"
ANSWER = """
for line in sys.stdin:
    m = json.loads(line); k = m.get('method')
    if k == 'initialize': out(id=m['id'], result={'protocolVersion': 1})
    elif k == 'session/new': open('seen.txt','w').write(m['params']['cwd']); out(id=m['id'], result={'sessionId':'s'})
    elif k == 'session/prompt':
        PROMPT
"""


def agent(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "agent.py"
    path.write_text(HEAD + body)
    return [sys.executable, str(path)]


def gone(pid: int) -> bool:
    for _ in range(60):
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            return True
        if state == "Z":
            return True
        time.sleep(0.05)
    return False


def test_the_agent_is_given_an_absolute_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    argv = agent(tmp_path, ANSWER.replace("PROMPT", "out(id=m['id'], result={'stopReason':'end_turn'})"))
    acp_client.ask(argv, "hi", Path("."), timeout_s=10)
    assert (tmp_path / "seen.txt").read_text() == str(tmp_path.resolve())


def test_an_agent_that_never_reads_cannot_outlast_the_timeout(tmp_path):
    argv = agent(
        tmp_path,
        "a=json.loads(sys.stdin.readline()); out(id=a['id'], result={'protocolVersion':1})\n"
        "b=json.loads(sys.stdin.readline()); out(id=b['id'], result={'sessionId':'s'})\ntime.sleep(60)\n",
    )
    started = time.monotonic()
    with pytest.raises(acp_client.AcpError):
        acp_client.ask(argv, "x" * 3_000_000, tmp_path, timeout_s=2)
    assert time.monotonic() - started < 10


def test_a_helper_left_behind_by_an_agent_that_exits_is_stopped(tmp_path):
    body = ANSWER.replace(
        "PROMPT",
        "p=subprocess.Popen(['sleep','60']); open('pid','w').write(str(p.pid)); "
        "out(id=m['id'], result={'stopReason':'end_turn'}); os._exit(0)",
    )
    started = time.monotonic()
    acp_client.ask(agent(tmp_path, body), "hi", tmp_path, timeout_s=10)
    assert gone(int((tmp_path / "pid").read_text()))
    assert time.monotonic() - started < 9


def test_a_link_to_freebuff_is_still_freebuff(tmp_path, monkeypatch):
    target = tmp_path / "freebuff-install" / "run"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\ntouch started\n")
    target.chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "helper").symlink_to(target)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(acp_client.AcpError, match="freebuff"):
        acp_client.ask(["helper"], "hi", tmp_path, timeout_s=5)
    assert not (tmp_path / "started").exists()


def test_the_help_says_refusing_is_not_a_sandbox(capsys):
    with pytest.raises(SystemExit):
        cli.main(["acp", "--help"])
    assert "not sandboxed" in " ".join(capsys.readouterr().out.split())


def test_private_words_are_not_sent_to_an_outside_tool(tmp_path, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(acp_client, "ask", lambda *a, **k: sent.append(a))
    cfg = {"seats": {"private_keywords": ["diagnosis"]}}
    args = cli.build_parser().parse_args(["acp", "--ask", "gemini", "--cwd", str(tmp_path), "my Diagnosis is x"])
    assert cli.cmd_acp(cfg, args) == 1
    assert sent == []
    assert "private" in capsys.readouterr().err
