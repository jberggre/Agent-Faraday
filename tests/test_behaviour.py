"""The behavioural stage: proof by execution, and what it still cannot promise.

Measured on this host 2026-11-21: a user-scope systemd unit runs and blocks the
network, but user namespaces are denied, so the filesystem is not isolated. These
tests pin the parts that are true here and the fail-closed paths everywhere else.
"""
from __future__ import annotations

import pytest

from faraday_ops import plugin_api
from faraday_ops.workbench import sandbox
from mcp_servers import verifier_gate as vg

from tests.conftest import requires_sandbox


@pytest.fixture()
def db(tmp_path):
    return tmp_path / "knowledge.db"


def behaviour(result):
    return [check for check in result["checks"] if check["tool"] == "behaviour"]


@requires_sandbox
def test_a_working_artifact_passes_and_says_what_it_isolated(db):
    result = vg.verify_artifact("print('hello')\n", "python", db_path=db, behavioural=True)

    assert result["verified"] is True
    assert result["behavioural"] is True
    check = behaviour(result)[0]
    assert check["ran"] is True and check["ok"] is True
    assert "hello" in check["output"]
    if sandbox.available():
        assert "network: blocked" in check["output"]
        assert "filesystem: isolated" in check["output"]
    else:
        # The systemd fallback leaves AF_UNIX open, so it must not claim network isolation.
        assert "IP sockets: refused" in check["output"]
        assert "filesystem and IPC: NOT isolated" in check["output"]


@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")
def test_an_artifact_cannot_write_outside_its_scratch_dir(db, tmp_path):
    target = tmp_path / "escaped.txt"
    code = f"open({str(target)!r}, 'w').write('x')\n"
    result = vg.verify_artifact(code, "python", db_path=db, behavioural=True)
    assert not target.exists()
    assert result["verified"] is False


@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")
def test_an_artifact_cannot_read_the_home_directory(db, tmp_path, monkeypatch):
    secret = tmp_path / "home_secret.txt"
    secret.write_text("token", encoding="utf-8")
    code = f"print(open({str(secret)!r}).read())\n"
    result = vg.verify_artifact(code, "python", db_path=db, behavioural=True)
    assert result["verified"] is False
    assert "token" not in behaviour(result)[0]["output"]


@requires_sandbox
def test_code_that_parses_and_crashes_is_rejected(db):
    result = vg.verify_artifact("raise RuntimeError('boom')\n", "python", db_path=db, behavioural=True)

    assert result["verified"] is False
    assert behaviour(result)[0]["ok"] is False
    assert "boom" in behaviour(result)[0]["output"]


@requires_sandbox
def test_code_that_would_exfiltrate_cannot_reach_the_network(db):
    code = "import socket\nsocket.create_connection(('1.1.1.1', 443), timeout=2)\n"
    result = vg.verify_artifact(code, "python", db_path=db, behavioural=True)
    assert result["verified"] is False


def test_the_stage_is_absent_unless_asked_for(db):
    result = vg.verify_artifact("print('hello')\n", "python", db_path=db)
    assert result["behavioural"] is False
    assert behaviour(result) == []


def test_a_language_with_no_execution_check_fails_closed(db):
    """A plugin language with no behavioural verifier fails closed."""
    registry = plugin_api.Registry()
    host = plugin_api.PluginHost("fake-demo", registry)
    host.verifier("demolang", ".demo", lambda path, artifact_id: [
        vg.Check("demo_check", ran=True, ok=True, output="ok")
    ])
    registry.verifiers.update(host.staged["verifiers"])
    plugin_api.set_active(registry)
    try:
        result = vg.verify_artifact("x", "demolang", db_path=db, behavioural=True)
        assert result["verified"] is False
        check = behaviour(result)[0]
        assert check["ran"] is False
        assert "no behavioural verifier" in check["output"]
    finally:
        plugin_api.set_active(None)


@requires_sandbox
def test_bash_is_executed_too(db):
    # A shebang is required: shellcheck fails a delivered script without one
    # (SC2148), which is the gate doing its job rather than a test artefact.
    ok = vg.verify_artifact("#!/usr/bin/env bash\necho hi\n", "bash", db_path=db, behavioural=True)
    assert ok["verified"] is True
    bad = vg.verify_artifact("#!/usr/bin/env bash\nexit 3\n", "bash", db_path=db, behavioural=True)
    assert bad["verified"] is False


@pytest.mark.skipif(vg.find_tool("shellcheck") is None, reason="the missing-shebang finding comes from shellcheck")
@requires_sandbox
def test_a_shebang_less_bash_script_is_rejected(db):
    result = vg.verify_artifact("echo hi\n", "bash", db_path=db, behavioural=True)
    assert result["verified"] is False
    assert any("SC2148" in check["output"] for check in result["checks"] if check["ran"])
