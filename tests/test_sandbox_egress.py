"""A networked command that gets the proxy's socket, and nothing else of the network."""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from faraday_ops.workbench import sandbox
from faraday_ops.workbench.egress_proxy import EgressProxy, Limits
from test_egress_proxy import _fake_resolve, _local_connect_factory, _LocalTCPServer, policy

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")

CONNECT = """
import base64, os, socket, sys, urllib.parse
address = urllib.parse.urlsplit(os.environ['HTTPS_PROXY'])
login = ''
if address.username:  # macOS: the port is on the shared loopback, so it asks for a token
    pair = ('%s:%s' % (address.username, address.password)).encode()
    login = 'Proxy-Authorization: Basic %s\\r\\n' % base64.b64encode(pair).decode()
s = socket.create_connection((address.hostname, address.port), 5)
s.sendall(('CONNECT %s HTTP/1.1\\r\\n%s\\r\\n' % (sys.argv[1], login)).encode())
head = s.recv(4096).decode().split('\\r\\n')[0]
print(head)
if ' 200 ' in head:
    s.sendall(b'hello'); s.shutdown(socket.SHUT_WR); print(s.recv(100).decode())
"""


@pytest.fixture
def short():
    folder = Path(tempfile.mkdtemp(prefix="eg-", dir="/tmp"))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def run(work, argv, sock, timeout=20, mode="workspace-write"):
    command = sandbox.wrap(argv, work, mode, network=True, proxy=sock)
    assert "--share-net" not in command
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)


def py(code, *args):
    return [str(Path(sys.executable).resolve()), "-c", code, *args]


def echo(conn):
    data = conn.recv(100)
    conn.sendall(b"got " + data)
    conn.close()


@pytest.fixture
def proxied(short):
    resolve, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(echo) as server:
        connect, _ = _local_connect_factory(server.port)
        with EgressProxy(
            "r", policy(["a.com:8443"]), short / "p", resolve=resolve, connect=connect, limits=Limits(head_s=2)
        ):
            yield short / "p" / "proxy.sock", server


def test_a_listed_site_is_reached_through_the_proxy(work, proxied):
    done = run(work, py(CONNECT, "a.com:8443"), proxied[0])
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["HTTP/1.1 200 Connection Established", "got hello"]


def test_a_site_not_listed_is_refused(work, proxied):
    assert "403" in run(work, py(CONNECT, "b.com:8443"), proxied[0]).stdout


@pytest.mark.parametrize("target", ["host", "public", "resolver"])
def test_there_is_no_other_way_out(work, proxied, target):
    port = proxied[1].port
    code = {
        "host": f"import socket; socket.create_connection(('127.0.0.1', {port}), 3)",
        "public": "import socket; socket.create_connection(('1.1.1.1', 443), 3)",
        "resolver": "import socket; socket.getaddrinfo('example.com', 443)",
    }[target]
    done = run(work, py(code), proxied[0])
    assert done.returncode != 0 and ("Error" in done.stderr or "gaierror" in done.stderr)


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS has no abstract sockets")
def test_abstract_sockets_of_the_host_are_out_of_reach(work, proxied):
    name = f"\0faraday-test-{os.getpid()}"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(name)
        listener.listen(1)
        code = f"import socket; socket.socket(socket.AF_UNIX).connect({name!r})"
        assert run(work, py(code), proxied[0]).returncode != 0


def test_every_proxy_variable_points_at_the_forwarder_and_the_command_keeps_its_own_exit(work, proxied):
    code = (
        "import os,sys; print([os.environ.get(n,'') for n in "
        "('HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy','ALL_PROXY','NO_PROXY','no_proxy','NODE_USE_ENV_PROXY')]); sys.exit(7)"
    )
    done = run(work, py(code), proxied[0])
    assert done.returncode == 7
    shown = re.sub(r"//faraday:[\w-]+@", "//", done.stdout)  # macOS adds a token
    assert shown.count("http://127.0.0.1:") == 5 and done.stdout.count("localhost,127.0.0.1") == 2


def test_many_connections_at_once_work_and_the_forwarder_ends_with_the_command(work, proxied):
    many = "import base64,os,socket,threading,urllib.parse\na=urllib.parse.urlsplit(os.environ['HTTPS_PROXY'])\nout=[]\n"
    many += "k=base64.b64encode(('%s:%s'%(a.username,a.password)).encode())\n"
    many += "auth=b'Proxy-Authorization: Basic '+k+b'\\r\\n' if a.username else b''\ndef one():\n"
    many += "  s=socket.create_connection((a.hostname,a.port),5); s.sendall(b'CONNECT a.com:8443 HTTP/1.1\\r\\n'+auth+b'\\r\\n')\n"
    many += "  s.recv(200); s.sendall(b'x'); s.shutdown(1); out.append(s.recv(50))\n"
    many += "ts=[threading.Thread(target=one) for _ in range(10)]\n[t.start() for t in ts]; [t.join() for t in ts]; print(out.count(b'got x'))"
    started = time.monotonic()
    done = run(work, py(many), proxied[0])
    assert done.stdout.strip() == "10", done.stderr
    assert time.monotonic() - started < 15
    # The forwarder is ended by the sandbox's end, which can land a moment after run() returns.
    deadline = time.monotonic() + 5
    while True:
        listed = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, check=True).stdout
        # Only this test's forwarder counts: its command line carries this test's own script.
        mine = [line for line in listed.splitlines() if ("faraday-egress-forward" in line or "sandbox_macos_launch" in line) and "got x" in line]
        if not mine or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    assert not mine, mine


def test_a_proxy_that_is_gone_means_no_network_at_all(work, short):
    for bad in (short / "missing.sock", short):
        with pytest.raises(ValueError, match="proxy"):
            sandbox.wrap(["true"], work, "workspace-write", network=True, proxy=bad)
    plain = short / "file"
    plain.write_text("x")
    with pytest.raises(ValueError, match="proxy"):
        sandbox.wrap(["true"], work, "workspace-write", network=True, proxy=plain)


def test_a_proxy_that_stops_while_the_command_runs_is_not_replaced(work, short):
    sock = short / "s.sock"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(sock))
        listener.listen(1)
        command = sandbox.wrap(py("import time; time.sleep(1)\n" + CONNECT, "a.com:8443"), work, "workspace-write", network=True, proxy=sock)
        holder = {}

        def go():
            holder["done"] = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)

        thread = threading.Thread(target=go)
        thread.start()
        time.sleep(0.4)
    thread.join()
    assert "200" not in holder["done"].stdout


def test_a_command_that_cannot_start_says_so(work, proxied):
    done = run(work, ["no-such-program-here"], proxied[0])
    assert done.returncode == (71 if sys.platform == "darwin" else 127) and "no-such-program-here" in done.stderr


def test_a_proxy_without_network_is_not_given(work, proxied):
    command = sandbox.wrap(["true"], work, "workspace-write", proxy=proxied[0])
    assert str(proxied[0]) not in command


@pytest.mark.skipif(sys.platform != "darwin", reason="Linux shares the host's network instead")
def test_macos_gives_no_network_without_a_proxy(work):
    with pytest.raises(ValueError, match="egress proxy"):
        sandbox.wrap(["true"], work, "workspace-write", network=True)


@pytest.mark.skipif(sys.platform == "darwin", reason="bubblewrap options; macOS is the test above")
def test_the_sandbox_without_a_proxy_is_as_before(work):
    assert "--share-net" in sandbox.wrap(["true"], work, "workspace-write", network=True)
    assert "--share-net" not in sandbox.wrap(["true"], work, "workspace-write")


def test_without_the_sandbox_a_proxy_is_an_error_not_the_open_network(work, proxied):
    with pytest.raises(ValueError, match="sandbox"):
        sandbox.wrap(["true"], work, "off", network=True, proxy=proxied[0])


def test_a_socket_the_command_could_replace_is_refused(work):
    short = Path(os.path.relpath(work / "s.sock"))
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(short))
        with pytest.raises(ValueError, match="outside the workspace"):
            sandbox.wrap(["true"], work, "workspace-write", network=True, proxy=work / "s.sock")


def test_the_forwarder_is_not_the_commands_child_and_survives_its_signals(work, proxied):
    if sys.platform == "darwin":
        # macOS has no process namespace: if signals got out, kill(-1) below would end the owner's whole session.
        probe = run(work, py("import os, sys; os.kill(int(sys.argv[1]), 0)", str(os.getpid())), proxied[0])
        assert "PermissionError" in probe.stderr, "the sandbox does not hold signals; not sending any"
    code = (
        "import os, signal, time\n"
        "try:\n    os.waitpid(-1, os.WNOHANG); print('child')\nexcept ChildProcessError:\n    print('none')\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); os.kill(-1, signal.SIGTERM); time.sleep(0.2)\n" + CONNECT
    )
    done = run(work, py(code, "a.com:8443"), proxied[0])
    assert done.stdout.splitlines()[0] == "none"
    assert "200" in done.stdout
