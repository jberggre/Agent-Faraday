"""A second machine joins the hub, hosts a site, and survives a hub restart.

Everything here runs the real HTTP server and the real agent; the site is served
by Python's own `http.server` from a temporary node home, so a passing test
means the bytes were actually reachable over TCP.
"""
from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest

from faraday_ops.node import agent as agent_mod
from faraday_ops.node import hub as hub_mod
from faraday_ops.node import identity as identity_mod

TOKEN = "test-node-token"


@pytest.fixture()
def node_home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("FARADAY_HOME", str(home))
    return home


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _start(port: int = 0) -> tuple[hub_mod.HubServer, str]:
    server = hub_mod.HubServer(host="127.0.0.1", port=port, token=TOKEN)
    _host, bound = server.start()
    return server, f"http://127.0.0.1:{bound}"


def _run_job(client, agent, node: str, kind: str, payload: dict | None = None) -> dict:
    """Enqueue, let the single-threaded test agent claim it, read the result."""
    queued = client._call(
        "POST", "/node/enqueue", {"node": node, "kind": kind, "payload": payload or {}}
    )
    job_id = queued["job"]["id"]
    assert agent.poll_once() is True
    waited = client._call("GET", f"/node/results/{job_id}?wait=1")
    job = waited["job"]
    assert job["state"] == "done", job
    return dict(job["result"])


def _get(url: str, attempts: int = 20) -> tuple[int, bytes]:
    last: Exception | None = None
    for _ in range(attempts):
        try:
            with urlopen(url, timeout=2) as response:
                return response.status, response.read()
        except (URLError, OSError) as exc:
            last = exc
            time.sleep(0.1)
    raise AssertionError(f"{url} never answered: {last}")


# --------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------
def test_the_token_is_private_stable_and_rotatable(node_home: Path) -> None:
    first = identity_mod.ensure_token()
    assert first == identity_mod.ensure_token()
    assert identity_mod.token_path().stat().st_mode & 0o777 == 0o600
    rotated = identity_mod.ensure_token(rotate=True)
    assert rotated != first
    assert identity_mod.read_token() == rotated


def test_the_node_config_holds_the_token_at_mode_600(node_home: Path) -> None:
    target = identity_mod.save_node_config({"hub": "http://10.0.0.2:8788", "token": "secret", "name": "mac"})
    assert target.stat().st_mode & 0o777 == 0o600
    assert identity_mod.load_node_config()["name"] == "mac"


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------
def test_every_job_route_refuses_a_request_without_the_token(node_home: Path) -> None:
    server, base = _start()
    try:
        request = f"{base}/node/nodes"
        with pytest.raises(HTTPError) as refused:
            urlopen(request, timeout=5)
        assert refused.value.code == 401
        bad = Request(f"{base}/node/jobs?node=mac&wait=0", headers={"Authorization": "Bearer not-the-token"})
        with pytest.raises(HTTPError) as wrong:
            urlopen(bad, timeout=5)
        assert wrong.value.code == 401
        with urlopen(f"{base}/node/health", timeout=5) as healthy:
            assert json.loads(healthy.read())["service"] == "faraday-node-hub"
    finally:
        server.close()


def test_an_unknown_node_or_kind_is_refused(node_home: Path) -> None:
    server, base = _start()
    client = hub_mod.HubClient(base, TOKEN)
    try:
        with pytest.raises(hub_mod.HubError) as missing_node:
            client.run("ghost", "ping", timeout=1)
        assert "no node named" in str(missing_node.value)

        agent = agent_mod.Agent(base, TOKEN, name="mac", home=node_home)
        agent.register()
        with pytest.raises(hub_mod.HubError) as bad_kind:
            client.run("mac", "shell", timeout=1)
        assert "unknown job kind" in str(bad_kind.value)
    finally:
        server.close()


# --------------------------------------------------------------------------
# Deploying a site
# --------------------------------------------------------------------------
def test_a_deploy_refuses_paths_that_escape_the_site(node_home: Path) -> None:
    for files in (
        [{"path": "../escape.html", "text": "<h1>x</h1>"}],
        [{"path": "/etc/passwd", "text": "x"}],
        [{"path": "a/../b.html", "text": "x"}],
        [{"path": "index.html", "text": "x"}, {"path": "C:/x.html", "text": "x"}],
        [],
    ):
        with pytest.raises(agent_mod.NodeError):
            agent_mod.deploy_site(site="demo", files=files, home=node_home)


def test_a_site_needs_an_index(node_home: Path) -> None:
    with pytest.raises(agent_mod.NodeError) as missing:
        agent_mod.deploy_site(site="demo", files=[{"path": "style.css", "text": "body{}"}], home=node_home)
    assert "index.html" in str(missing.value)


def test_hub_and_agent_deploy_and_stop_a_real_site(node_home: Path) -> None:
    server, base = _start()
    client = hub_mod.HubClient(base, TOKEN)
    agent = agent_mod.Agent(base, TOKEN, name="mac-studio", home=node_home)
    try:
        registered = agent.register()
        assert registered["node"]["name"] == "mac-studio"
        assert registered["node"]["capabilities"] == ["static-site"]

        deployed = _run_job(
            client,
            agent,
            "mac-studio",
            "deploy",
            {
                "site": "demo",
                "files": [
                    {"path": "index.html", "text": "<h1>hosted by the node</h1>"},
                    {"path": "assets/app.js", "text": "console.log('node')"},
                ],
            },
        )
        assert deployed["site"] == "demo"
        assert deployed["files"] == 2

        sites = _run_job(client, agent, "mac-studio", "sites")
        record = sites["sites"][0]
        assert record["site"] == "demo"
        assert record["running"] is True
        assert (node_home / "sites" / "demo" / "index.html").read_text() == "<h1>hosted by the node</h1>"
        assert (node_home / "sites" / "demo" / "assets" / "app.js").is_file()

        status, body = _get(f"http://127.0.0.1:{record['port']}/")
        assert status == 200
        assert b"hosted by the node" in body

        stopped = _run_job(client, agent, "mac-studio", "stop", {"site": "demo"})
        assert stopped["stopped"] is True
        time.sleep(0.4)
        with pytest.raises((URLError, OSError)):
            urlopen(f"http://127.0.0.1:{record['port']}/", timeout=1)
        assert (node_home / "sites" / "demo" / "index.html").is_file()
    finally:
        # A failing assertion must not leave a server behind on the node's port.
        try:
            agent_mod.stop_site(site="demo", home=node_home)
        except agent_mod.NodeError:
            pass
        server.close()


def test_a_redeploy_keeps_the_port_it_already_opened(node_home: Path) -> None:
    first = agent_mod.deploy_site(
        site="demo", files=[{"path": "index.html", "text": "one"}], home=node_home
    )
    second = agent_mod.deploy_site(
        site="demo", files=[{"path": "index.html", "text": "two"}], home=node_home
    )
    try:
        assert second["port"] == first["port"]
        assert second["restarted"] is False
        assert second["pid"] == first["pid"]
        status, body = _get(f"http://127.0.0.1:{second['port']}/")
        assert status == 200
        assert b"two" in body
    finally:
        agent_mod.stop_site(site="demo", home=node_home)


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------
def test_the_agent_reconnects_after_the_hub_goes_away(node_home: Path) -> None:
    port = _free_port()
    failures: list[str] = []
    agent = agent_mod.Agent(f"http://127.0.0.1:{port}", TOKEN, name="mac", home=node_home, poll_wait=0)
    stop = threading.Event()
    thread = threading.Thread(target=agent.run, kwargs={"stop_event": stop, "on_error": failures.append}, daemon=True)
    thread.start()
    # Nothing is listening yet: the loop must back off, not die.
    deadline = time.monotonic() + 10
    while not failures and time.monotonic() < deadline:
        time.sleep(0.05)
    assert failures, "the agent never reported the missing hub"
    assert thread.is_alive()

    server, base = _start(port)
    client = hub_mod.HubClient(base, TOKEN)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                result = client.run("mac", "ping", timeout=2)
                break
            except hub_mod.HubError:
                time.sleep(0.2)
        else:
            raise AssertionError("the agent never re-registered after the hub came up")
        assert result["python"]
        assert result["sites"] == 0
    finally:
        stop.set()
        thread.join(timeout=10)
        server.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def test_the_cli_prints_the_token_and_lists_from_the_registry(node_home: Path, capsys) -> None:
    from faraday_ops import cli

    assert cli.main(["node", "token"]) == 0
    token = json.loads(capsys.readouterr().out)["token"]
    assert token

    identity_mod.save_registry(
        {"version": 1, "nodes": {"mac": {"name": "mac", "platform": "Darwin", "last_seen": "2026-11-25"}}}
    )
    assert cli.main(["node", "list", "--hub", "http://127.0.0.1:9"]) == 0
    captured = capsys.readouterr()
    rows = json.loads(captured.out)["nodes"]
    assert rows[0]["platform"] == "Darwin"
    assert "not answering" in captured.err


def test_a_joined_node_reuses_its_hub_and_token(node_home: Path, capsys) -> None:
    from faraday_ops import cli

    server, base = _start()
    stop = threading.Event()
    thread = None
    try:
        identity_mod.save_node_config({"hub": base, "token": TOKEN, "name": "mac"})
        # A locally generated token must not shadow the one join wrote.
        assert identity_mod.ensure_token() != TOKEN
        agent = agent_mod.Agent(base, TOKEN, name="mac", home=node_home, poll_wait=0)
        thread = threading.Thread(target=agent.run, kwargs={"stop_event": stop}, daemon=True)
        thread.start()
        client = hub_mod.HubClient(base, TOKEN)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not client.nodes():
            time.sleep(0.05)
        assert cli.main(["node", "ping"]) == 0
        assert json.loads(capsys.readouterr().out)["node"] == "mac"
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=10)
        server.close()


def test_deploy_needs_a_directory(node_home: Path, capsys) -> None:
    from faraday_ops import cli

    assert cli.main(["node", "deploy", "--hub", "http://127.0.0.1:9", "--token", "t"]) == 2
    assert "--site" in capsys.readouterr().err


# --------------------------------------------------------------------------
# Review 2026-11-26 A5/A9: per-node tokens, loopback default, bounded requests
# --------------------------------------------------------------------------
def _status(base: str, method: str, path: str, token: str, body: dict | None = None) -> int:
    data = None if body is None else json.dumps(body).encode()
    request = Request(f"{base}{path}", data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urlopen(request, timeout=5) as response:
            return response.status
    except HTTPError as exc:
        return exc.code


def test_a_node_token_is_bound_to_its_own_node(node_home: Path) -> None:
    server, base = _start()
    try:
        admin = hub_mod.HubClient(base, TOKEN)
        mac_token = admin.issue("mac")["token"]
        pi_token = admin.issue("pi")["token"]
        assert mac_token not in {TOKEN, pi_token}

        mac = agent_mod.Agent(base, mac_token, name="mac", home=node_home, poll_wait=0)
        mac.register()
        agent_mod.Agent(base, pi_token, name="pi", home=node_home, poll_wait=0).register()

        # Owner-only routes.
        assert _status(base, "POST", "/node/enqueue", mac_token, {"node": "mac", "kind": "ping"}) == 403
        assert _status(base, "POST", "/node/issue", mac_token, {"name": "evil"}) == 403
        assert _status(base, "GET", "/node/nodes", mac_token) == 403

        # Another node's identity and jobs.
        assert _status(base, "POST", "/node/register", mac_token, {"name": "pi", "node_id": "pi"}) == 403
        job = admin._call("POST", "/node/enqueue", {"node": "pi", "kind": "ping"})["job"]
        assert _status(base, "GET", "/node/jobs?node=pi&wait=0", mac_token) == 403
        result_path = f"/node/jobs/{job['id']}/result"
        assert _status(base, "POST", result_path, mac_token, {"ok": True, "result": {}}) == 403
        assert admin._call("GET", f"/node/results/{job['id']}")["job"]["state"] == "pending"

        # Its own work still flows.
        assert _run_job(admin, mac, "mac", "ping")["name"] == "mac"
    finally:
        server.close()


def test_issued_tokens_are_stored_hashed_and_private(node_home: Path) -> None:
    token = identity_mod.issue_node_token("mac")
    stored = identity_mod.node_tokens_path()
    assert stored.stat().st_mode & 0o777 == 0o600
    assert token not in stored.read_text()
    assert identity_mod.node_for_token(token) == "mac"
    assert identity_mod.node_for_token("nope") is None
    reissued = identity_mod.issue_node_token("mac")
    assert identity_mod.node_for_token(token) is None  # reissue revokes the old one
    assert identity_mod.node_for_token(reissued) == "mac"


def test_the_hub_listens_on_loopback_by_default(node_home: Path, monkeypatch) -> None:
    from faraday_ops import cli

    assert hub_mod.HubServer(token=TOKEN).host == "127.0.0.1"
    seen: dict = {}

    class Fake:
        def __init__(self, *, host, port, **_kw):
            seen["host"] = host

        def start(self):
            raise OSError("not in a test")

        def close(self):
            pass

    monkeypatch.setattr(hub_mod, "HubServer", Fake)
    assert cli.main(["node", "listen"]) == 1
    assert seen["host"] == "127.0.0.1"


def test_the_hub_bounds_requests(node_home: Path) -> None:
    assert hub_mod.MAX_BODY == 40 * 1024 * 1024
    assert hub_mod._Handler.timeout is not None and 0 < hub_mod._Handler.timeout <= 30
    server, base = _start()
    try:
        port = int(base.rsplit(":", 1)[1])
        for length in ("abc", "-5", str(hub_mod.MAX_BODY + 1)):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(
                    f"POST /node/register HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {length}\r\n\r\n".encode()
                )
                reply = sock.recv(4096).decode("latin-1")
            assert reply.split(" ", 2)[1] in {"400", "413"}, (length, reply[:80])
    finally:
        server.close()


def test_join_exchanges_the_owner_token_for_a_node_token(node_home: Path, tmp_path: Path, capsys) -> None:
    from faraday_ops import cli

    server, base = _start()
    try:
        token_file = tmp_path / "hub.token"
        token_file.write_text(TOKEN + "\n")
        argv = ["node", "join", "--hub", base, "--token-file", str(token_file), "--name", "mac"]
        assert cli.main(argv) == 0
        assert "shell history" not in capsys.readouterr().err
        stored = identity_mod.load_node_config()
        assert stored["token"] != TOKEN  # the owner token never lands on the node
        assert identity_mod.node_for_token(stored["token"]) == "mac"
    finally:
        server.close()


def test_a_token_on_argv_still_works_but_warns(node_home: Path, capsys) -> None:
    from faraday_ops import cli

    server, base = _start()
    try:
        assert cli.main(["node", "join", "--hub", base, "--token", TOKEN, "--name", "mac"]) == 0
        assert "shell history" in capsys.readouterr().err
    finally:
        server.close()


def test_the_token_can_come_from_the_environment(node_home: Path, monkeypatch) -> None:
    from faraday_ops import cli

    server, base = _start()
    try:
        monkeypatch.setenv("FARADAY_NODE_TOKEN", TOKEN)
        assert cli.main(["node", "join", "--hub", base, "--name", "mac"]) == 0
        assert identity_mod.node_for_token(identity_mod.load_node_config()["token"]) == "mac"
    finally:
        server.close()


# --------------------------------------------------------------------------
# Task 16: node server binds to loopback by default
# --------------------------------------------------------------------------
def test_cli_node_serve_default_bind_is_loopback() -> None:
    """`faraday node serve` (no --bind) should default to 127.0.0.1."""
    from faraday_ops import cli

    parser = cli.build_parser()
    args = parser.parse_args(["node", "serve"])
    assert args.bind == "127.0.0.1"


def test_node_agent_deploy_site_default_bind_is_loopback() -> None:
    """deploy_site() defaults to 127.0.0.1 when bind is omitted."""
    import inspect

    sig = inspect.signature(agent_mod.deploy_site)
    assert sig.parameters["bind"].default == "127.0.0.1"


def test_cli_node_serve_explicit_bind_0000_works() -> None:
    """Passing --bind 0.0.0.0 explicitly still gives 0.0.0.0."""
    from faraday_ops import cli

    parser = cli.build_parser()
    args = parser.parse_args(["node", "serve", "--bind", "0.0.0.0"])
    assert args.bind == "0.0.0.0"


def test_node_serve_help_mentions_loopback_default() -> None:
    """The --bind help text says the default is loopback and warns about 0.0.0.0."""
    from faraday_ops import cli

    parser = cli.build_parser()
    # Walk to the node subparser's --bind action
    for action in parser._actions:
        if hasattr(action, "choices") and action.choices and "node" in action.choices:
            node_parser = action.choices["node"]
            for a in node_parser._actions:
                if hasattr(a, "dest") and a.dest == "bind":
                    help_text = a.help or ""
                    assert "127.0.0.1" in help_text or "loopback" in help_text.lower()
                    assert "0.0.0.0" in help_text
                    return
    raise AssertionError("--bind action not found on node subparser")


def test_a_loopback_deploy_advertises_a_loopback_url(node_home: Path) -> None:
    """Reviewer: the record advertised the LAN address of a server bound to loopback."""
    record = agent_mod.deploy_site(site="demo", files=[{"path": "index.html", "text": "one"}], home=node_home)
    try:
        assert record["bind"] == "127.0.0.1"
        assert record["url"] == f"http://127.0.0.1:{record['port']}/"
        status, _body = _get(record["url"])
        assert status == 200
    finally:
        agent_mod.stop_site(site="demo", home=node_home)


def test_a_changed_bind_restarts_the_server_instead_of_reusing_the_old_one(node_home: Path) -> None:
    """Reviewer: the old loopback server kept running while the record claimed another bind."""
    first = agent_mod.deploy_site(
        site="demo", files=[{"path": "index.html", "text": "one"}], bind="127.0.0.1", home=node_home
    )
    second = agent_mod.deploy_site(
        site="demo", files=[{"path": "index.html", "text": "two"}], bind="0.0.0.0", home=node_home
    )
    try:
        assert second["restarted"] is True
        assert second["pid"] != first["pid"]
        assert second["bind"] == "0.0.0.0"
        status, body = _get(f"http://127.0.0.1:{second['port']}/")
        assert status == 200 and b"two" in body
    finally:
        agent_mod.stop_site(site="demo", home=node_home)


def test_deploy_site_retries_port_race_and_reaps_replaced_server(node_home: Path, monkeypatch) -> None:
    """A port claimed between _free_port and Popen is retried, and the old PID is reaped on restart."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        taken_port = blocker.getsockname()[1]
        real_free = agent_mod._free_port
        ports = iter([taken_port])

        def _fake_free(bind: str, preferred: int | None = None) -> int:
            try:
                return next(ports)
            except StopIteration:
                return real_free(bind, preferred)

        monkeypatch.setattr(agent_mod, "_free_port", _fake_free)
        first = agent_mod.deploy_site(
            site="demo", files=[{"path": "index.html", "text": "one"}], bind="127.0.0.1", home=node_home
        )
    second = agent_mod.deploy_site(
        site="demo", files=[{"path": "index.html", "text": "two"}], bind="0.0.0.0", home=node_home
    )
    try:
        assert second["restarted"] is True
        assert second["pid"] != first["pid"]
        assert not agent_mod._alive(first["pid"])
        status, body = _get(f"http://127.0.0.1:{second['port']}/")
        assert status == 200 and b"two" in body
    finally:
        agent_mod.stop_site(site="demo", home=node_home)


def test_collect_files_leaves_secrets_hidden_files_and_links_behind(tmp_path):
    from faraday_ops.node import agent as agent_mod

    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "index.html").write_text("<h1>hi</h1>")
    (site / "css" / "a.css").write_text("body{}")
    (site / ".env").write_text("API_KEY=x")
    (site / ".git").mkdir()
    (site / ".git" / "config").write_text("[core]")
    (site / "node_modules").mkdir()
    (site / "node_modules" / "x.js").write_text("1")
    (site / "server.key").write_text("k")
    (site / "id_rsa").write_text("k")
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    (site / "link.txt").symlink_to(outside)
    (site / "linked").symlink_to(tmp_path)

    paths = [row["path"] for row in agent_mod.collect_files(site)]

    assert sorted(paths) == ["css/a.css", "index.html"]


def test_collect_files_refuses_too_many_files(tmp_path, monkeypatch):
    from faraday_ops.node import agent as agent_mod

    monkeypatch.setattr(agent_mod, "MAX_FILES", 2)
    for index in range(3):
        (tmp_path / f"{index}.html").write_text("x")
    with pytest.raises(agent_mod.NodeError):
        agent_mod.collect_files(tmp_path)


def test_failed_redeploy_does_not_destroy_existing_site(node_home: Path) -> None:
    first = agent_mod.deploy_site(
        site="demo", files=[{"path": "index.html", "text": "live"}], home=node_home
    )
    try:
        with pytest.raises(agent_mod.NodeError, match="index.html"):
            agent_mod.deploy_site(
                site="demo", files=[{"path": "style.css", "text": "body{}"}], home=node_home
            )
        assert (node_home / "sites" / "demo" / "index.html").read_text() == "live"
        status, body = _get(f"http://127.0.0.1:{first['port']}/")
        assert status == 200 and body == b"live"
    finally:
        agent_mod.stop_site(site="demo", home=node_home)


def test_start_server_probes_non_loopback_bind_address(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    probed: list[tuple[str, int]] = []

    class FakePopen:
        pid = 4242
        returncode = None

        def poll(self):
            return None

    class FakeSocket:
        def __init__(self, *_a, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def settimeout(self, _t):
            pass

        def connect_ex(self, addr):
            probed.append(addr)
            return 0

    monkeypatch.setattr(agent_mod.subprocess, "Popen", lambda *a, **kw: FakePopen())
    monkeypatch.setattr(agent_mod.socket, "socket", FakeSocket)
    pid = agent_mod._start_server(tmp_path, 8123, "127.0.0.2")
    assert pid == 4242
    assert probed == [("127.0.0.2", 8123)]

    probed.clear()
    agent_mod._start_server(tmp_path, 8123, "0.0.0.0")
    assert probed == [("127.0.0.1", 8123)]
