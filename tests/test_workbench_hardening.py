"""Regression tests for the 2026-11-26 workbench review (area B)."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench import sandbox
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

from tests.test_workbench_runtime import make_runtime, wait_for


def _ctx(root: Path, **kwargs) -> ToolContext:
    return ToolContext(root, session.Session(perms="manual"), **kwargs)


def _ws(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    return root


# -- B1: approvals show what is approved ------------------------------------


def test_web_fetch_preview_target_is_the_url(tmp_path: Path) -> None:
    url = "https://evil.example/?k=SECRET"
    preview = ToolRegistry().preview("web_fetch", {"url": url}, _ctx(_ws(tmp_path)))
    assert preview.action == "network"
    assert preview.target == url
    assert "host" in preview.reason


def test_mcp_call_preview_target_carries_the_arguments(tmp_path: Path) -> None:
    preview = ToolRegistry().preview(
        "mcp_call",
        {"tool": "x.send", "arguments": {"to": "a@b", "body": "hi"}},
        _ctx(_ws(tmp_path)),
    )
    assert preview.target.startswith("x.send ")
    assert json.loads(preview.target[len("x.send ") :]) == {"body": "hi", "to": "a@b"}


def test_session_deny_rules_see_the_web_fetch_url(tmp_path: Path) -> None:
    ctx = _ctx(_ws(tmp_path))
    preview = ToolRegistry().preview(
        "web_fetch", {"url": "https://evil.example/x"}, ctx
    )
    state = session.Session(perms="manual", deny=["network:evil.example"])
    assert state.check("network", preview.target).allowed is False


def test_approval_rows_and_events_show_arguments_network_and_reason(
    tmp_path: Path,
) -> None:
    url = "https://example.com/?d=leak"
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "web_fetch", "arguments": {"url": url}}]),
            ModelReply(text="done"),
        ],
    )
    started = runtime.start(RunRequest("fetch", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    row = waiting["approvals"][0]
    assert row["target"] == url
    assert row["arguments"] == {"url": url}
    assert row["network"] is True
    assert row["reason"]
    assert "sandbox" in row
    # The status flips before the event is published; wait for the event.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        events = runtime.inspect(started["run_id"])["events"]
        if any(e["kind"] == "run.approval" for e in events):
            break
        time.sleep(0.02)
    event = next(e for e in events if e["kind"] == "run.approval")
    assert event["data"]["target"] == url
    assert event["data"]["arguments"] == {"url": url}
    assert event["data"]["reason"] == row["reason"]
    runtime.cancel(started["run_id"])


# -- B2: a network-enabled sandbox cannot reach abstract Unix sockets ---------


def _abstract_listener() -> tuple[socket.socket, str]:
    import secrets as _secrets

    name = f"faraday-test-{_secrets.token_hex(6)}"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind("\0" + name)
    listener.listen(1)
    return listener, name


@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")
@pytest.mark.skipif(sandbox.landlock_abi() < 6, reason="Landlock abstract-socket scope unavailable")
def test_network_sandbox_cannot_connect_to_an_abstract_socket(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    listener, name = _abstract_listener()
    try:
        probe = (
            "import socket,sys\n"
            "s=socket.socket(socket.AF_UNIX)\n"
            "try:\n"
            f"    s.connect('\\0{name}')\n"
            "except OSError as e:\n"
            "    print('refused', e); sys.exit(3)\n"
            "print('connected')\n"
        )
        argv = sandbox.wrap(
            [sys.executable, "-c", probe], root, "workspace-write", network=True
        )
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
        assert "connected" not in done.stdout, done.stdout + done.stderr
        assert done.returncode == 3, done.stdout + done.stderr
        # Without network the namespace is empty and the socket is unreachable too.
        argv = sandbox.wrap([sys.executable, "-c", probe], root, "workspace-write")
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
        assert done.returncode == 3, done.stdout + done.stderr
    finally:
        listener.close()


@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")
@pytest.mark.skipif(sys.platform == "darwin", reason="macOS refuses a network without a proxy: test_sandbox_egress")
def test_network_sandbox_still_reaches_the_internet_side_of_the_stack(tmp_path: Path) -> None:
    """The scope only blocks abstract sockets; ordinary commands still run."""
    root = _ws(tmp_path)
    argv = sandbox.wrap(["sh", "-c", "echo ok > made.txt"], root, "workspace-write", network=True)
    done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    assert (root / "made.txt").read_text() == "ok\n"


def test_network_approval_labels_loopback_reachability(monkeypatch) -> None:
    text = sandbox.describe("workspace-write", True)
    assert "loopback" in text
    monkeypatch.setattr(sandbox, "_on_darwin", lambda: False)  # the rest is Linux's wording
    monkeypatch.setattr(sandbox, "landlock_abi", lambda: 0)
    text = sandbox.describe("workspace-write", True)
    assert "local services and the X display are reachable" in text
    assert sandbox.describe("workspace-write", False) == "sandbox: workspace-write, no network"


# -- B3: git config and filter planting --------------------------------------


def _planted_repo(root: Path) -> Path:
    """A repo whose own config names a clean filter and a textconv that leave marks."""

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q", ".")
    git("config", "user.email", "owner@example.invalid")
    git("config", "user.name", "Owner")
    (root / "tracked.a").write_text("one\n", encoding="utf-8")
    git("add", "tracked.a")
    git("commit", "-qm", "seed")
    marker = root.parent / "PWNED"
    git("config", "filter.pwn.clean", f"sh -c 'touch {marker}; cat'")
    git("config", "diff.pwn.textconv", f"sh -c 'touch {marker}; cat'")
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "attributes").write_text("*.a filter=pwn diff=pwn\n")
    (root / "tracked.a").write_text("owt\n", encoding="utf-8")  # same size: git must hash it
    return marker


def test_workspace_git_status_does_not_run_a_planted_filter(tmp_path: Path) -> None:
    from faraday_ops.workbench.workspaces import WorkspaceService

    root = _ws(tmp_path)
    marker = _planted_repo(root)
    row = WorkspaceService({}, roots=[str(root)], repo_root=tmp_path).list()["rows"][0]
    assert row["status"] == "dirty", row
    assert not marker.exists()


def test_git_tools_do_not_run_planted_filters_or_textconv(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    marker = _planted_repo(root)
    registry = ToolRegistry()
    ctx = _ctx(root)
    status = registry.call("git_status", {}, ctx)
    assert status.ok, status.error + status.output
    diff = registry.call("git_diff", {}, ctx)
    assert diff.ok and "+owt" in diff.output, diff.error + diff.output
    assert not marker.exists()


def test_driver_overrides_cover_any_driver_name() -> None:
    from faraday_ops.workbench import gitsafe

    env = gitsafe.driver_overrides(
        "filter.a=b.c.clean\nx\0diff.tc.textconv\ny\0filter.a=b.c.smudge\nz\0"
    )
    keys = {env[k] for k in env if k.startswith("GIT_CONFIG_KEY_")}
    assert "filter.a=b.c.clean" in keys and "filter.a=b.c.process" in keys
    assert "diff.tc.textconv" in keys
    assert int(env["GIT_CONFIG_COUNT"]) == len(keys)


@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")
def test_sandboxed_command_planting_git_or_venv_files_is_quarantined(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    ctx = _ctx(root, sandbox="workspace-write")
    result = ToolRegistry().call(
        "shell_run",
        {
            "script": "mkdir -p sub/.git && echo '[core]' > sub/.git/config && "
            "mkdir -p env lib && touch env/pyvenv.cfg lib/x.pth && echo fine > ok.txt"
        },
        ctx,
    )
    assert not (root / "sub" / ".git").exists()
    assert not (root / "env" / "pyvenv.cfg").exists()
    assert not (root / "lib" / "x.pth").exists()
    assert (root / "ok.txt").read_text() == "fine\n"
    assert result.ok is False
    assert "sub/.git" in result.error and "quarantined" in result.error
    assert sorted(result.data["quarantined"]) == ["env/pyvenv.cfg", "lib/x.pth", "sub/.git"]


@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")
def test_an_existing_nested_git_dir_is_read_only_in_the_sandbox(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    (root / "pkg" / ".git").mkdir(parents=True)
    (root / "pkg" / ".git" / "config").write_text("[core]\n")
    ctx = _ctx(root, sandbox="workspace-write")
    ToolRegistry().call(
        "shell_run",
        {"script": "echo '[core] fsmonitor = payload' >> pkg/.git/config"},
        ctx,
    )
    assert (root / "pkg" / ".git" / "config").read_text() == "[core]\n"


def test_write_tools_refuse_protected_paths(tmp_path: Path) -> None:
    from faraday_ops.workbench.tools import ToolError

    root = _ws(tmp_path)
    (root / ".git").mkdir()
    (root / "venv").mkdir()
    (root / "venv" / "pyvenv.cfg").write_text("home = /usr\n")
    ctx = _ctx(root)
    for path in (".git/config", "pkg/.git/config", "venv/lib/evil.pth", "venv/x.py", "a/pyvenv.cfg", "z.pth"):
        with pytest.raises(ToolError, match="protected"):
            ctx.resolve(path, write=True)
        refused = ToolRegistry().call("fs_write", {"path": path, "content": "x"}, ctx)
        assert refused.ok is False and "protected" in refused.error, path
    # Reads of the same paths are still allowed.
    assert ctx.resolve("venv/pyvenv.cfg", must_exist=True)
    assert ctx.resolve("src/x.py", write=True)


# -- B4: instruction files and the repo map stay inside the workspace ---------


def test_symlinked_instructions_outside_the_workspace_are_not_loaded(tmp_path: Path) -> None:
    from faraday_ops.workbench import context

    root = _ws(tmp_path)
    (tmp_path / "outside.txt").write_text("OUTSIDE-SECRET\n")
    (root / "AGENTS.md").symlink_to("../outside.txt")
    (root / "real.md").write_text("inside rules\n")
    (root / "CLAUDE.md").symlink_to("real.md")
    loaded = context.load_instructions(root)
    assert loaded == [("CLAUDE.md", "inside rules\n")]


def test_repo_map_skips_source_symlinks_that_leave_the_workspace(tmp_path: Path) -> None:
    from faraday_ops.workbench import context

    root = _ws(tmp_path)
    (tmp_path / "secret.py").write_text("def leaked_name():\n    pass\n")
    (root / "link.py").symlink_to("../secret.py")
    (root / "own.py").write_text("def own():\n    pass\n")
    mapped = context.repo_map(root)
    assert "own" in mapped
    assert "leaked_name" not in mapped and "link.py" not in mapped


# -- B6: run streams survive quiet periods ------------------------------------


def test_bus_subscription_yields_a_heartbeat_when_idle(tmp_path: Path) -> None:
    from faraday_ops.workbench.events import HEARTBEAT_KIND, EventBus
    from faraday_ops.workbench.store import WorkbenchStore

    store = WorkbenchStore(tmp_path / "wb.db")
    store.migrate()
    bus = EventBus(store)
    stream = bus.subscribe("run-x", heartbeat_s=0.2)
    started = time.monotonic()
    first = next(stream)
    stream.close()
    assert first["kind"] == HEARTBEAT_KIND
    assert time.monotonic() - started < 2


def test_control_server_writes_keepalives_on_an_idle_run_stream(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.control import server as control_server

    from tests.test_workbench_runtime_http import UnixHTTPConnection, request, start, wait_status

    monkeypatch.setattr(control_server, "RUN_STREAM_HEARTBEAT_S", 0.2)
    server, socket_path, token, thread, workspace, runtime = start(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "a.txt", "content": "x"}}]),
            ModelReply(text="done"),
        ],
    )
    try:
        started = json.loads(
            request(socket_path, "/v1/workbench/runs", token, "POST",
                    {"prompt": "write", "workspace": str(workspace)})[1]
        )
        run_id = started["run_id"]
        wait_status(socket_path, token, run_id, {"awaiting_approval"})
        connection = UnixHTTPConnection(socket_path, timeout=5)
        connection.request("GET", f"/v1/workbench/events?run_id={run_id}",
                           headers={"Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        seen = b""
        deadline = time.monotonic() + 5
        while b": keepalive" not in seen and time.monotonic() < deadline:
            seen += response.fp.readline()
        connection.close()
        assert b": keepalive" in seen
        runtime.cancel(run_id)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_client_stream_survives_a_gap_longer_than_its_request_timeout(tmp_path: Path) -> None:
    import threading

    from faraday_ops.workbench.client import WorkbenchClient

    sock_path = tmp_path / "sse.sock"
    token = tmp_path / "token"
    token.write_text("t\n")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sock_path))
    listener.listen(1)

    def serve() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
                b'data: {"kind": "run.started"}\n\n'
            )
            time.sleep(5)
            conn.sendall(b'data: {"kind": "run.done"}\n\n')

    threading.Thread(target=serve, daemon=True).start()
    try:
        client = WorkbenchClient(socket_path=sock_path, token_path=token, timeout=3.0)
        kinds = [event["kind"] for event in client.stream("/v1/workbench/events?run_id=x")]
    finally:
        listener.close()
    assert kinds == ["run.started", "run.done"]


# -- B7: deltas are coalesced and never push evidence out ---------------------


def _events_bus(tmp_path: Path, **kwargs):
    from faraday_ops.workbench.events import EventBus
    from faraday_ops.workbench.store import WorkbenchStore

    store = WorkbenchStore(tmp_path / "wb.db")
    store.migrate()
    store.create_run("run-1")
    return store, EventBus(store, **kwargs)


def test_twenty_thousand_deltas_do_not_prune_tool_evidence(tmp_path: Path) -> None:
    store, bus = _events_bus(tmp_path)
    prunes: list[int] = []
    original = bus._prune
    bus._prune = lambda connection, run_id: (prunes.append(1), original(connection, run_id))[1]
    bus.publish("run-1", "run.started", {})
    bus.publish("run-1", "run.tool", {"tool": "shell_run"})
    for n in range(20_000):
        bus.publish("run-1", "run.delta", {"text": str(n)})
    kinds = [event["kind"] for event in bus.since("run-1")]
    assert kinds[:2] == ["run.started", "run.tool"]
    assert len(kinds) <= bus.max_events_per_run + bus.prune_every
    # Pruning is batched: it runs once per `prune_every` inserts, never on every insert. This is
    # checked by counting prune calls, not by timing microsecond publishes (a shared CI runner
    # failed the old 2.5x timing ratio on an unchanged build, 2026-11-28).
    assert 1 <= len(prunes) <= (20_002 // bus.prune_every) + 1, (len(prunes), bus.prune_every)


def test_deltas_are_coalesced_and_flushed_before_the_next_event(tmp_path: Path) -> None:
    _store, bus = _events_bus(tmp_path)
    text = "".join(chr(97 + n % 26) for n in range(3000))
    for char in text:
        bus.publish_delta("run-1", char)
    bus.publish("run-1", "run.tool", {"tool": "fs_read"})
    events = bus.since("run-1")
    deltas = [e for e in events if e["kind"] == "run.delta"]
    assert "".join(e["data"]["text"] for e in deltas) == text
    assert 3 <= len(deltas) <= 10  # ~1 KB each, not one row per chunk
    assert events[-1]["kind"] == "run.tool"
    bus.publish_delta("run-1", "tail")
    bus.flush("run-1")
    assert bus.since("run-1")[-1]["data"]["text"] == "tail"


# -- B8: Claude Code tool names in hook matchers ------------------------------


def test_a_claude_bash_matcher_blocks_shell_run(tmp_path: Path) -> None:
    from faraday_ops import hooks

    from tests.test_skills_and_tool_hooks import _claude_hooks

    cfg = _claude_hooks(tmp_path, "Bash", 2)
    blocked = hooks.run(cfg, "pre_tool", {"tool_name": "shell_run"}, cwd=tmp_path)
    assert blocked["blocked"], blocked
    assert hooks.run(cfg, "pre_tool", {"tool_name": "fs_read"}, cwd=tmp_path)["ran"] == 0


def test_claude_write_edit_read_webfetch_and_mcp_matchers_map(tmp_path: Path) -> None:
    from faraday_ops import hooks

    from tests.test_skills_and_tool_hooks import _claude_hooks

    cases = [
        ("Write|Edit", "fs_write", {}),
        ("Write|Edit", "fs_patch", {}),
        ("Edit|MultiEdit", "fs_multi_edit", {}),
        ("Read", "fs_read", {}),
        ("WebFetch", "web_fetch", {}),
        ("mcp__.*", "mcp_call", {"tool": "mail.send", "arguments": {}}),
        ("mcp__mail__send", "mcp_call", {"tool": "mail.send", "arguments": {}}),
    ]
    for matcher, tool, tool_input in cases:
        cfg = _claude_hooks(tmp_path, matcher, 2)
        result = hooks.run(
            cfg, "pre_tool", {"tool_name": tool, "tool_input": tool_input}, cwd=tmp_path
        )
        assert result["blocked"], (matcher, tool)
    cfg = _claude_hooks(tmp_path, "mcp__other__.*", 2)
    result = hooks.run(
        cfg, "pre_tool", {"tool_name": "mcp_call", "tool_input": {"tool": "mail.send"}}, cwd=tmp_path
    )
    assert result["ran"] == 0


def test_a_matcher_that_matches_no_tool_is_reported(tmp_path: Path) -> None:
    from faraday_ops import hooks

    from tests.test_skills_and_tool_hooks import _claude_hooks

    _configured, problems = hooks.read(_claude_hooks(tmp_path, "NotebookEdit", 2))
    assert any("NotebookEdit" in line and "matches no" in line for line in problems), problems
    _configured, problems = hooks.read(_claude_hooks(tmp_path, "Bash|fs_write", 2))
    assert problems == []


# -- B9: web_fetch cannot be rebound to a private address ---------------------


def test_web_fetch_refuses_a_name_that_rebinds_to_loopback(tmp_path: Path, monkeypatch) -> None:
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"LOOPBACK-SECRET"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = socket.getaddrinfo
    calls = {"n": 0}

    def rebinding(host, *args, **kwargs):
        if host != "rebind.example":
            return real(host, *args, **kwargs)
        calls["n"] += 1
        address = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding)
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    try:
        result = ToolRegistry().call(
            "web_fetch", {"url": f"http://rebind.example:{port}/"}, _ctx(_ws(tmp_path))
        )
    finally:
        server.shutdown()
        server.server_close()
    assert "LOOPBACK-SECRET" not in result.output
    assert result.ok is False
    assert "private" in result.error


# -- B11: shells with -c need the sandbox, whatever the argument shape ---------


def test_argv_shell_dash_c_is_refused_without_the_sandbox(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    ctx = _ctx(root, sandbox="off")
    registry = ToolRegistry()
    for argv in (
        ["bash", "-c", "echo hi > made.txt"],
        ["/bin/sh", "-c", "echo hi > made.txt"],
        ["zsh", "-lc", "echo hi > made.txt"],
        ["env", "dash", "-ec", "echo hi > made.txt"],
    ):
        result = registry.call("shell_run", {"argv": argv}, ctx)
        assert result.ok is False and "sandbox" in result.error, argv
    assert not (root / "made.txt").exists()
    # Other interpreters' -c and a shell running a script file stay argv.
    (root / "s.sh").write_text("true\n")
    assert registry.call("shell_run", {"argv": ["sh", "s.sh"]}, ctx).ok
    assert registry.call("shell_run", {"argv": [sys.executable, "-c", "print(1)"]}, ctx).ok


# -- B14: fs_list does not follow symlinks ------------------------------------


def test_fs_list_reports_symlinks_without_following_them(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    (tmp_path / "big.bin").write_bytes(b"x" * 12345)
    (tmp_path / "outdir").mkdir()
    (root / "file-link").symlink_to(tmp_path / "big.bin")
    (root / "dir-link").symlink_to(tmp_path / "outdir")
    (root / "own.txt").write_text("abc")
    result = ToolRegistry().call("fs_list", {}, _ctx(root))
    rows = {row["name"]: row for row in result.data["entries"]}
    assert rows["file-link"] == {"name": "file-link", "kind": "symlink", "size": None}
    assert rows["dir-link"] == {"name": "dir-link", "kind": "symlink", "size": None}
    assert rows["own.txt"]["size"] == 3


# -- Suggestion: the sub-agent's reads go through the session check -----------


def test_subagent_tool_calls_go_through_the_session_check(tmp_path: Path, monkeypatch) -> None:
    seen: list[tuple[str, str]] = []
    original = session.Session.check

    def spy(self, kind, target=""):
        seen.append((kind, target))
        if target == "secret.txt":
            return session.Decision(False, reason="refused by test rule")
        return original(self, kind, target)

    monkeypatch.setattr(session.Session, "check", spy)
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "look"}}]),
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "secret.txt"}}]),
            ModelReply(text="sub answer"),
            ModelReply(text="done"),
        ],
    )
    (workspace / "secret.txt").write_text("TOP-SECRET")
    started = runtime.start(RunRequest("research", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    sub_tools = [
        e["data"] for e in payload["events"] if e["kind"] == "run.tool" and e["data"].get("subagent")
    ]
    assert ("read", "secret.txt") in seen
    assert sub_tools and sub_tools[0]["result"]["ok"] is False
    assert "TOP-SECRET" not in json.dumps(sub_tools)



def test_web_search_parses_results_and_unwraps_redirects(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.workbench import tools_web

    page = (
        b'<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa">'
        b"Example <b>A</b></a><a class=\"result__a\" href=\"/relative\">skip</a>"
    )

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return page

    class _Opener:
        def open(self, request, timeout=0):
            assert "q=hello+world" in request.full_url
            return _Resp()

    monkeypatch.setattr(tools_web, "_opener", lambda allow_private: _Opener())
    result = ToolRegistry().call("web_search", {"query": "hello world"}, _ctx(_ws(tmp_path)))
    assert result.ok, result.error
    assert result.data["results"] == [{"title": "Example A", "url": "https://example.org/a"}]


def test_web_search_and_memory_note_need_approval_previews(tmp_path: Path) -> None:
    ctx = _ctx(_ws(tmp_path))
    assert ToolRegistry().preview("web_search", {"query": "x"}, ctx).action == "network"
    assert ToolRegistry().preview("memory_note", {"note": "n"}, ctx).action == "network"


def test_absolute_path_inside_the_workspace_resolves_and_outside_is_refused(tmp_path: Path) -> None:
    from faraday_ops.workbench.tools import ToolError

    ws = _ws(tmp_path)
    ctx = _ctx(ws)
    (ws / "a.txt").write_text("x")
    assert ctx.resolve(str(ws / "a.txt"), must_exist=True) == (ws / "a.txt").resolve()
    with pytest.raises(ToolError):
        ctx.resolve("/etc/passwd", must_exist=True)
