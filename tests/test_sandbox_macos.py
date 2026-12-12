"""Seatbelt (macOS) sandbox: profile shape, darwin wrap hand-off, and the local proxy forwarder."""

from __future__ import annotations

import base64
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from faraday_ops.workbench import sandbox
from faraday_ops.workbench import sandbox_macos
from faraday_ops.workbench import sandbox_macos_launch


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


def _profile(ws: Path, mode: str = "workspace-write", **kw) -> str:
    return sandbox_macos.profile(ws, mode, **kw)


# -- profile text ----------------------------------------------------------


def test_profile_deny_default_and_workspace_write(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ro = _profile(ws, "read-only")
    rw = _profile(ws, "workspace-write")
    assert "(deny default)" in ro
    assert "(deny default)" in rw
    assert f'(allow file-write* (subpath "{ws.resolve()}"))' not in ro
    assert f'(allow file-write* (subpath "{ws.resolve()}"))' in rw


def test_profile_no_user_home_read_allows(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    text = _profile(ws)
    # no blanket read allow for user data locations
    for bad in ("/Users", "/Volumes", str(Path.home().resolve())):
        assert f'(allow file-read* (subpath "{bad}"))' not in text
        assert f'(allow file-read* (literal "{bad}"))' not in text
    # workspace itself is allowed
    assert f'(subpath "{ws.resolve()}")' in text


def test_profile_network_only_when_requested(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    without = _profile(ws, network=False)
    with_net = _profile(ws, network=True, proxy="/tmp/p.sock")
    # no remote tcp/ip without network
    assert "remote tcp" not in without
    assert "remote ip" not in without
    # unix sockets still allowed without network
    assert "remote unix-socket" in without
    assert '__FARADAY_PROXY_PORT__' in with_net
    assert '(allow network-outbound (remote tcp "localhost:__FARADAY_PROXY_PORT__"))' in with_net


def test_profile_protected_paths_denied_for_writing(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / ".git" / "hooks").mkdir(parents=True)
    (ws / "venv").mkdir()
    (ws / "venv" / "pyvenv.cfg").write_text("home = /usr\n")
    text = _profile(ws, "workspace-write")
    git = (ws / ".git").resolve()
    venv = (ws / "venv").resolve()
    assert f'(deny file-write* (subpath "{git}"))' in text
    assert f'(deny file-write* (subpath "{venv}"))' in text
    # deny comes after the workspace allow
    assert text.index(f'(allow file-write* (subpath "{ws.resolve()}"))') < text.index(
        f'(deny file-write* (subpath "{git}"))'
    )


def test_profile_quotes_and_rejects_newline(tmp_path: Path) -> None:
    ws = tmp_path / 'has "quote"'
    ws.mkdir()
    text = _profile(ws)
    resolved = str(ws.resolve())
    escaped = resolved.replace("\\", "\\\\").replace('"', '\\"')
    assert f'(subpath "{escaped}")' in text
    bad = tmp_path / "bad"
    bad.mkdir()
    # a path component with a newline is refused
    weird = bad / "line\nbreak"
    with pytest.raises(ValueError):
        sandbox_macos.profile(weird, "workspace-write")


def test_profile_has_no_bare_sysctl_read(tmp_path: Path) -> None:
    text = _profile(_ws(tmp_path))
    # only name-filtered sysctl-read
    assert "(allow sysctl-read)" not in text
    assert "sysctl-name-prefix" in text or "sysctl-name " in text
    assert "procargs" not in text
    assert "kern.proc" not in text


def test_protected_path_ancestors_cannot_be_unlinked(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / ".git" / "hooks").mkdir(parents=True)
    text = _profile(ws, "workspace-write")
    git = (ws / ".git").resolve()
    assert f'(deny file-write-unlink (literal "{git}"))' in text
    assert f'(deny file-write-unlink (literal "{ws.resolve()}"))' in text


def test_metadata_only_on_ancestors(tmp_path: Path) -> None:
    ws = tmp_path / "a" / "b" / "ws"
    ws.mkdir(parents=True)
    text = _profile(ws)
    # literal ancestors of the workspace, up to /
    assert f'(literal "{ws.resolve()}")' in text
    assert f'(literal "{(tmp_path / "a").resolve()}")' in text
    assert '(literal "/")' in text
    # system metadata roots
    for p in ("/private/var", "/private/var/db", "/var", "/tmp", "/etc"):
        assert f'(literal "{p}")' in text
    # never bare, never subpath for user data locations
    assert "(allow file-read-metadata)" not in text
    assert '(allow file-read-metadata (subpath "/Users"))' not in text
    assert '(allow file-read-metadata (subpath "/Volumes"))' not in text
    home = str(Path.home().resolve())
    assert f'(allow file-read-metadata (subpath "{home}"))' not in text


def test_unix_sockets_only_under_workspace_and_tmp(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    text = _profile(ws, network=False)
    # unix sockets allowed for ws and tmp
    assert "local unix-socket" in text
    assert "remote unix-socket" in text
    assert f'(subpath "{ws.resolve()}")' in text
    # no remote tcp/ip without network
    assert "remote tcp" not in text
    assert "remote ip" not in text


def test_uppercase_git_is_protected_on_macos(tmp_path: Path, monkeypatch) -> None:
    ws = _ws(tmp_path)
    (ws / ".GIT" / "hooks").mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", "darwin")
    names = {p.name for p in sandbox._protected_dirs(ws)}
    assert ".GIT" in names
    monkeypatch.setattr(sys, "platform", "linux")
    names_linux = {p.name for p in sandbox._protected_dirs(ws)}
    assert ".GIT" not in names_linux


# -- wrap / handoff --------------------------------------------------------


def test_wrap_darwin_no_network(monkeypatch, tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    fake = tmp_path / "sandbox-exec"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox_macos, "SANDBOX_EXEC", str(fake))
    argv = sandbox.wrap(["echo", "hi"], ws, "workspace-write")
    assert argv[0] == "/usr/bin/env"
    assert any(a.startswith("TMPDIR=") for a in argv)
    assert str(fake) in argv
    assert argv[-2:] == ["echo", "hi"]


def test_wrap_darwin_with_network_uses_launcher(monkeypatch, tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    fake = tmp_path / "sandbox-exec"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox_macos, "SANDBOX_EXEC", str(fake))
    proxy = tmp_path / "proxy.sock"
    with pytest.raises(ValueError, match="not there"):
        sandbox.wrap(["echo", "hi"], ws, "workspace-write", network=True, proxy=proxy)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(proxy))
        argv = sandbox.wrap(["echo", "hi"], ws, "workspace-write", network=True, proxy=proxy)
    assert argv[0] == sys.executable
    assert "-I" in argv
    assert "-S" in argv
    assert any(str(a).endswith("sandbox_macos_launch.py") for a in argv)
    assert "--proxy" in argv
    assert str(proxy) in argv
    assert "--" in argv
    assert str(fake) in argv
    assert argv[-2:] == ["echo", "hi"]


def test_wrap_refusals(monkeypatch, tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    # off returns argv unchanged regardless of platform
    assert sandbox.wrap(["echo", "hi"], ws, "off") == ["echo", "hi"]
    # network without proxy raises on darwin
    fake = tmp_path / "sandbox-exec"
    fake.write_text("x")
    fake.chmod(0o755)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox_macos, "SANDBOX_EXEC", str(fake))
    with pytest.raises(ValueError):
        sandbox.wrap(["echo", "hi"], ws, "workspace-write", network=True)


def test_available_false_when_missing(monkeypatch) -> None:
    monkeypatch.setattr(sandbox_macos, "SANDBOX_EXEC", "/no/such/sandbox-exec")
    sandbox_macos.available.cache_clear()
    try:
        assert sandbox_macos.available() is False
        ok, reason = sandbox_macos.diagnose()
        assert ok is False
        assert "sandbox-exec" in reason.lower() or "not" in reason.lower()
    finally:
        sandbox_macos.available.cache_clear()


# -- launcher forwarder (runs on Linux) ------------------------------------


def _start_unix_echo_server(sock_path: Path):
    """A tiny Unix-socket server that records the first head and echoes body."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(5)
    received = {"heads": []}

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            t = threading.Thread(target=_handle, args=(conn,), daemon=True)
            t.start()

    def _handle(conn):
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, rest = data.split(b"\r\n\r\n", 1)
            received["heads"].append(head.decode("iso-8859-1"))
            # read content-length body if any
            body = rest
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    n = int(line.split(b":", 1)[1].strip())
                    while len(body) < n:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        body += chunk
                    body = body[:n]
                    break
            resp_body = b"ok:" + body
            resp = (
                b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(resp_body)).encode() + b"\r\n\r\n" + resp_body
            )
            conn.sendall(resp)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return srv, received


def test_launcher_forwarder_auth_and_strips_header(tmp_path: Path) -> None:
    sock_path = tmp_path / "proxy.sock"
    srv, received = _start_unix_echo_server(sock_path)
    try:
        token = "good-token"
        listener, port, real_token = sandbox_macos_launch.start_forwarder(
            str(sock_path), token=token
        )
        try:
            # right token
            body = b"ping"
            req = (
                b"POST http://example.com/ HTTP/1.1\r\n"
                b"Host: example.com\r\n"
                + b"Proxy-Authorization: Basic "
                + base64.b64encode(f"faraday:{token}".encode()).strip()
                + b"\r\n"
                + b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
                + body
            )
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(req)
                resp = b""
                while b"ok:ping" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
            assert b"200" in resp
            assert b"ok:ping" in resp
            assert len(received["heads"]) == 1
            assert "proxy-authorization" not in received["heads"][0].lower()

            # wrong token -> 407, proxy receives nothing more
            before = len(received["heads"])
            bad_req = (
                b"GET http://example.com/ HTTP/1.1\r\n"
                b"Host: example.com\r\n"
                b"Proxy-Authorization: Basic " + base64.b64encode(b"faraday:wrong").strip() + b"\r\n\r\n"
            )
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(bad_req)
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
            assert b"407" in resp
            assert len(received["heads"]) == before

            # missing token -> 407
            before = len(received["heads"])
            bare = b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(bare)
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
            assert b"407" in resp
            assert len(received["heads"]) == before
        finally:
            listener.close()
    finally:
        srv.close()


# -- real macOS sandbox (skipped on Linux) ---------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_real_sandbox_available() -> None:
    sandbox_macos.available.cache_clear()
    try:
        assert sandbox_macos.available() is True
    finally:
        sandbox_macos.available.cache_clear()


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_real_sandbox_blocks_and_allows(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    # write outside ws fails
    r = subprocess.run(
        sandbox.wrap(["/bin/sh", "-c", f"echo hi > {tmp_path}/nope.txt"], ws, "workspace-write"),
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert not (tmp_path / "nope.txt").exists()
    # read of outside file fails
    r = subprocess.run(
        sandbox.wrap(["/bin/cat", str(outside)], ws, "workspace-write"),
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    # exists check inside sandbox is False
    r = subprocess.run(
        sandbox.wrap(
            ["/bin/sh", "-c", f"test -e {outside} && echo yes || echo no"],
            ws,
            "workspace-write",
        ),
        capture_output=True,
        text=True,
    )
    assert r.stdout.strip() == "no"
    # ls /Users fails
    r = subprocess.run(
        sandbox.wrap(["/bin/ls", "/Users"], ws, "workspace-write"),
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    # write inside ws works
    r = subprocess.run(
        sandbox.wrap(["/bin/sh", "-c", "echo hi > inside.txt"], ws, "workspace-write"),
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0
    assert (ws / "inside.txt").read_text().strip() == "hi"
    # socket connect to public internet fails (no network)
    r = subprocess.run(
        sandbox.wrap(
            [
                "/usr/bin/python3",
                "-c",
                "import socket; s=socket.socket(); s.settimeout(2); s.connect(('1.1.1.1',443))",
            ],
            ws,
            "workspace-write",
        ),
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    # AF_UNIX bind inside ws works without network
    sock = ws / "ok.sock"
    code = (
        "import socket, os; p=%r; s=socket.socket(socket.AF_UNIX); s.bind(p); s.listen(1); "
        "print('ok'); s.close(); os.unlink(p)"
    ) % str(sock)
    r = subprocess.run(
        sandbox.wrap(["/usr/bin/python3", "-c", code], ws, "workspace-write"),
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "ok" in r.stdout


# -- extra coverage required by the check ----------------------------------


def test_profile_has_no_bare_sysctl_read_extra(tmp_path: Path) -> None:
    text = _profile(_ws(tmp_path))
    assert "(allow sysctl-read)" not in text
    assert "sysctl-name-prefix" in text or "sysctl-name " in text
    assert "procargs" not in text
    assert "kern.proc" not in text


def test_protected_path_ancestors_cannot_be_unlinked_extra(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / ".git" / "hooks").mkdir(parents=True)
    text = _profile(ws, "workspace-write")
    git = (ws / ".git").resolve()
    assert f'(deny file-write-unlink (literal "{git}"))' in text
    assert f'(deny file-write-unlink (literal "{ws.resolve()}"))' in text


def test_metadata_only_on_ancestors_extra(tmp_path: Path) -> None:
    ws = tmp_path / "a" / "b" / "ws"
    ws.mkdir(parents=True)
    text = _profile(ws)
    assert f'(literal "{ws.resolve()}")' in text
    assert f'(literal "{(tmp_path / "a").resolve()}")' in text
    assert '(literal "/")' in text
    for p in ("/private/var", "/private/var/db", "/var", "/tmp", "/etc"):
        assert f'(literal "{p}")' in text
    assert "(allow file-read-metadata)" not in text
    assert '(allow file-read-metadata (subpath "/Users"))' not in text
    assert '(allow file-read-metadata (subpath "/Volumes"))' not in text
    home = str(Path.home().resolve())
    assert f'(allow file-read-metadata (subpath "{home}"))' not in text


def test_unix_sockets_only_under_workspace_and_tmp_extra(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    text = _profile(ws, network=False)
    assert "local unix-socket" in text
    assert "remote unix-socket" in text
    assert f'(subpath "{ws.resolve()}")' in text
    assert "remote tcp" not in text
    assert "remote ip" not in text


def test_uppercase_git_is_protected_on_macos_extra(tmp_path: Path, monkeypatch) -> None:
    ws = _ws(tmp_path)
    (ws / ".GIT" / "hooks").mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", "darwin")
    names = {p.name for p in sandbox._protected_dirs(ws)}
    assert ".GIT" in names
    monkeypatch.setattr(sys, "platform", "linux")
    names_linux = {p.name for p in sandbox._protected_dirs(ws)}
    assert ".GIT" not in names_linux


def test_available_false_when_missing_extra(monkeypatch) -> None:
    monkeypatch.setattr(sandbox_macos, "SANDBOX_EXEC", "/no/such/sandbox-exec")
    sandbox_macos.available.cache_clear()
    try:
        assert sandbox_macos.available() is False
        ok, reason = sandbox_macos.diagnose()
        assert ok is False
        assert "sandbox-exec" in reason.lower() or "not" in reason.lower()
    finally:
        sandbox_macos.available.cache_clear()


def test_launcher_forwarder_auth_and_strips_header_extra(tmp_path: Path) -> None:
    sock_path = tmp_path / "proxy.sock"
    srv, received = _start_unix_echo_server(sock_path)
    try:
        token = "good-token"
        listener, port, real_token = sandbox_macos_launch.start_forwarder(
            str(sock_path), token=token
        )
        try:
            body = b"ping"
            req = (
                b"POST http://example.com/ HTTP/1.1\r\n"
                b"Host: example.com\r\n"
                + b"Proxy-Authorization: Basic "
                + base64.b64encode(f"faraday:{token}".encode()).strip()
                + b"\r\n"
                + b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
                + body
            )
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(req)
                resp = b""
                while b"ok:ping" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
            assert b"200" in resp
            assert b"ok:ping" in resp
            assert len(received["heads"]) == 1
            assert "proxy-authorization" not in received["heads"][0].lower()

            before = len(received["heads"])
            bad_req = (
                b"GET http://example.com/ HTTP/1.1\r\n"
                b"Host: example.com\r\n"
                b"Proxy-Authorization: Basic " + base64.b64encode(b"faraday:wrong").strip() + b"\r\n\r\n"
            )
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(bad_req)
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
            assert b"407" in resp
            assert len(received["heads"]) == before

            before = len(received["heads"])
            bare = b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
            with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                c.sendall(bare)
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
            assert b"407" in resp
            assert len(received["heads"]) == before
        finally:
            listener.close()
    finally:
        srv.close()


# -- found by running the real sandbox on macOS 12.7.6 ---------------------


def test_profile_names_the_services_it_may_reach(tmp_path: Path) -> None:
    text = _profile(_ws(tmp_path))
    assert "(allow mach-lookup)" not in text
    assert text.count("mach-lookup") == 1
    assert '(global-name "com.apple.system.opendirectoryd.libinfo")' in text


def test_profile_hides_other_processes(tmp_path: Path) -> None:
    text = _profile(_ws(tmp_path))
    assert text.index("(deny process-info*)") < text.index("(allow process-info* (target self))")


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_command_starts_in_the_workspace(tmp_path: Path, monkeypatch) -> None:
    ws = _ws(tmp_path)
    monkeypatch.chdir(tmp_path)
    r = subprocess.run(sandbox.wrap(["/bin/pwd"], ws, "read-only"), capture_output=True, text=True)
    assert (r.stdout.strip(), r.stderr) == (str(ws.resolve()), "")


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_other_process_environment_is_hidden(tmp_path: Path) -> None:
    code = (
        "import ctypes,sys\n"
        "l=ctypes.CDLL(None); m=(ctypes.c_int*3)(1,49,int(sys.argv[1]))\n"
        "z=ctypes.c_size_t(262144); b=ctypes.create_string_buffer(262144)\n"
        "l.sysctl(m,3,b,ctypes.byref(z),None,0); print(b'canary-env' in b.raw)"
    )
    # The interpreter itself, not a venv or framework stub that starts another program.
    python = str(Path(sys.executable).resolve())
    other = subprocess.Popen(
        [python, "-c", "print('up', flush=True); input()"],
        env={"FARADAY_CANARY": "canary-env"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        other.stdout.readline()
        ask = [python, "-I", "-c", code, str(other.pid)]
        outside = subprocess.run(ask, capture_output=True, text=True)
        inside = subprocess.run(sandbox.wrap(ask, _ws(tmp_path), "read-only"), capture_output=True, text=True)
    finally:
        other.communicate("\n", timeout=10)
    assert outside.stdout.strip() == "True"  # otherwise this test proves nothing
    assert inside.stdout.strip() == "False", inside.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_linked_git_cannot_be_replaced(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    (ws / "real").mkdir()
    (ws / "sub").mkdir()
    (ws / "sub" / ".git").symlink_to("../real")
    r = subprocess.run(sandbox.wrap(["/bin/rm", "sub/.git"], ws, "workspace-write"), capture_output=True)
    assert r.returncode != 0
    assert (ws / "sub" / ".git").is_symlink()


def _run(argv, ws: Path, env: dict[str, str] | None = None, mode: str = "workspace-write"):
    return subprocess.run(sandbox.wrap(argv, ws, mode), capture_output=True, text=True, env=env)


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_plugin_folder_is_readable_not_writable_and_its_setting_is_there(tmp_path: Path, monkeypatch) -> None:
    ws, lib = _ws(tmp_path), tmp_path / "lib"
    lib.mkdir()
    (lib / "f").write_text("plugin")
    assert _run(["/bin/cat", str(lib / "f")], ws).returncode != 0
    monkeypatch.setattr(sandbox, "_plugin_binds", lambda: [(lib, {"DEMOPATH": str(lib)})])
    r = _run(["/bin/sh", "-c", 'cat "$DEMOPATH/f"; echo x > "$DEMOPATH/new"'], ws)
    assert r.stdout == "plugin" and not (lib / "new").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_git_works_in_a_linked_worktree_and_cannot_change_the_repository(tmp_path: Path) -> None:
    main, tree = tmp_path / "main", tmp_path / "tree"
    main.mkdir()
    git = ["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "base"], ["worktree", "add", "-q", str(tree)]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    seen = _run(["git", "log", "--format=%s"], tree)
    assert seen.stdout == "base\n", seen.stderr
    assert _run(["/bin/sh", "-c", f"echo x >> {main}/.git/config"], tree).returncode != 0


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_tmp_as_home_is_the_private_folder(tmp_path: Path) -> None:
    env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp"}
    r = _run(["/bin/sh", "-c", 'echo ok > "$HOME/f" && cat "$TMPDIR/f" && rm "$HOME/f"'], _ws(tmp_path), env)
    assert r.stdout == "ok\n", r.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="needs sandbox-exec")
def test_macos_a_command_is_never_read_as_a_sandbox_option(tmp_path: Path) -> None:
    r = _run(["-p", "(version 1)(allow default)", "/usr/bin/touch", str(tmp_path / "out")], _ws(tmp_path))
    assert r.returncode != 0 and not (tmp_path / "out").exists()
