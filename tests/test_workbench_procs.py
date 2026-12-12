"""Background processes: the table, the three tools, and interpreter parity."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import host_os
from faraday_ops import session as session_mod
from faraday_ops.workbench import procs as procs_mod
from faraday_ops.workbench import sandbox as sandbox_mod
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

PY = sys.executable


def _wait(predicate, timeout=20.0):  # a shared CI runner under a full suite needs real headroom
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _table():
    return procs_mod.ProcessTable()


def test_read_returns_output_then_the_exit_code(tmp_path: Path) -> None:
    table = _table()
    pid = table.start([PY, "-c", "print('hello')"], tmp_path, dict(os.environ))
    assert _wait(lambda: table.read(pid)[3] is not None)
    text, nxt, truncated, code = table.read(pid)
    assert "hello" in text and code == 0 and truncated is False
    again, _, _, _ = table.read(pid, since=nxt)
    assert again == ""


def test_ring_buffer_keeps_the_newest_bytes_and_flags_truncation(tmp_path: Path) -> None:
    table = _table()
    script = "import sys; sys.stdout.write('a'*100000 + 'END'); sys.stdout.flush()"
    pid = table.start([PY, "-c", script], tmp_path, dict(os.environ))
    assert _wait(lambda: table.read(pid)[3] is not None)
    text, _, truncated, _ = table.read(pid, since=0)
    assert truncated is True and text.endswith("END") and len(text) <= procs_mod.RING_BYTES


def test_stop_kills_the_group_including_children(tmp_path: Path) -> None:
    table = _table()
    marker = tmp_path / "child.pid"
    script = (
        "import subprocess,sys,time;"
        f"c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        f"open(r'{marker}','w').write(str(c.pid));time.sleep(60)"
    )
    pid = table.start([PY, "-c", script], tmp_path, dict(os.environ))
    assert _wait(marker.exists)
    child = int(marker.read_text())
    table.stop(pid)
    assert _wait(lambda: not _alive(child))


def test_cap_of_four_is_enforced(tmp_path: Path) -> None:
    table = _table()
    try:
        for _ in range(procs_mod.MAX_PROCS):
            table.start([PY, "-c", "import time; time.sleep(30)"], tmp_path, dict(os.environ))
        with pytest.raises(procs_mod.ProcError, match="at most"):
            table.start([PY, "-c", "pass"], tmp_path, dict(os.environ))
    finally:
        table.stop_all()


def test_unknown_id_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(procs_mod.ProcError, match="unknown"):
        _table().stop("p9")


needs_sandbox = pytest.mark.skipif(not sandbox_mod.available(), reason="no usable bubblewrap")


def _ctx(ws: Path) -> ToolContext:
    return ToolContext(ws, session_mod.Session(mode="build", perms="smart"), sandbox="workspace-write")


@needs_sandbox
def test_tools_start_read_stop_round_trip(tmp_path: Path) -> None:
    reg, ctx = ToolRegistry(), _ctx(tmp_path)
    started = reg.call("proc_start", {"argv": ["python3", "-c", "print('up', flush=True); import time; time.sleep(30)"]}, ctx)
    assert started.ok, started.error
    pid = started.data["id"]
    try:
        assert _wait(lambda: "up" in reg.call("proc_read", {"id": pid}, ctx).output)
        assert reg.call("proc_read", {"id": pid}, ctx).data["state"] == "running"
    finally:
        stopped = reg.call("proc_stop", {"id": pid}, ctx)
    assert stopped.ok
    assert reg.call("proc_read", {"id": pid}, ctx).data["state"].startswith("exited")


@needs_sandbox
def test_shell_run_python3_sees_the_same_pytest_as_test_run(tmp_path: Path) -> None:
    result = ToolRegistry().call("shell_run", {"argv": ["python3", "-c", "import pytest"]}, _ctx(tmp_path))
    assert result.ok, result.error


def test_proc_start_previews_as_a_shell_approval(tmp_path: Path) -> None:
    preview = ToolRegistry().preview("proc_start", {"argv": ["python3", "-m", "http.server"]}, _ctx(tmp_path))
    assert preview.action == "shell" and "http.server" in " ".join(preview.command)


def test_unknown_proc_read_is_a_failed_result_not_an_exception(tmp_path: Path) -> None:
    result = ToolRegistry().call("proc_read", {"id": "p7"}, _ctx(tmp_path))
    assert result.ok is False and "unknown" in result.error


@needs_sandbox
def test_run_end_kills_processes_it_started(tmp_path: Path) -> None:
    import io

    from faraday_ops import budget, headless
    from faraday_ops.workbench.model import FakeModel, ModelReply

    ws = tmp_path / "ws"
    ws.mkdir()
    tag = "sleep-marker-4f1c9"
    model = FakeModel(
        [
            ModelReply(tool_calls=[{"name": "proc_start", "arguments": {"argv": ["python3", "-c", f"import time; time.sleep(60)  # {tag}"]}}]),
            ModelReply(text="started it"),
        ]
    )
    out = io.StringIO()
    code = headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        "start a server",
        str(ws),
        fmt="json",
        out=out,
        model_factory=lambda _c, _a: model,
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    assert code == 0, out.getvalue()
    def survivors() -> list[str]:
        found = []
        for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                text = cmdline.read_text(errors="ignore")
            except OSError:  # the process exited between the glob and the read
                continue
            if tag in text:
                try:
                    after = (cmdline.parent / "stat").read_text().rsplit(")", 1)[1].split()
                    detail = f"state={after[0]} ppid={after[1]} pgid={after[2]} sid={after[3]}"
                except (OSError, IndexError):
                    detail = "state=?"
                found.append(f"{cmdline.parent.name} ({detail}): {text.replace(chr(0), ' ')[:160]}")
        return found

    assert _wait(lambda: not survivors()), f"still running after the run ended: {survivors()}"


def test_stop_kills_descendants_even_after_the_parent_shell_has_exited(tmp_path: Path) -> None:
    """`bash -c 'sleep N & echo up'` exits at once while sleep keeps the group and the
    pipe alive; skipping killpg because poll() is set left it running past the run."""
    table = _table()
    pid = table.start(["bash", "-c", "sleep 307 & echo up"], tmp_path, dict(os.environ))
    assert _wait(lambda: "up" in table.read(pid)[0])

    leader = table._procs[pid].process.pid

    def alive() -> bool:
        """Is any process still in the group the table started (the leader has exited)?"""
        if not Path("/proc/self").exists():  # macOS has no /proc; ps gives the same columns
            rows = host_os.process_table() or []
            return any(row["pgid"] == leader and not str(row["stat"]).startswith("Z") for row in rows)
        for stat in Path("/proc").glob("[0-9]*/stat"):
            try:
                fields = stat.read_text().rsplit(")", 1)[1].split()
            except (OSError, IndexError):
                continue
            if fields[0] != "Z" and int(fields[2]) == leader:  # state, ppid, pgrp
                return True
        return False

    assert alive()
    table.stop_all()
    assert _wait(lambda: not alive())


# -- stopping must not depend on the happy path -------------------------------------

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    if not Path("/proc/self").exists():  # macOS has no /proc; ask ps
        rows = host_os.process_table() or []
        return any(row["pid"] == pid and not str(row["stat"]).startswith("Z") for row in rows)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return not stat.rsplit(")", 1)[1].lstrip().startswith("Z")


def test_alive_treats_proc_stat_disappearing_mid_check_as_gone(monkeypatch) -> None:
    """Process exiting between exists() and read_text() must count as gone, not raise."""
    monkeypatch.setattr(os, "kill", lambda _pid, _sig: None)
    monkeypatch.setattr(Path, "exists", lambda self: True)

    def vanished(self, *args, **kwargs):
        raise FileNotFoundError(str(self))

    monkeypatch.setattr(Path, "read_text", vanished)
    assert _alive(999999) is False


def test_stop_still_works_when_signalling_the_group_is_refused(tmp_path: Path, monkeypatch) -> None:
    table = _table()
    pid = table.start([PY, "-c", "import time; time.sleep(60)"], tmp_path, dict(os.environ))
    real = table._get(pid).process.pid

    def refused(_pgid, _sig):
        raise PermissionError("not permitted")

    monkeypatch.setattr(procs_mod.os, "killpg", refused)
    table.stop(pid)
    assert _wait(lambda: not _alive(real), timeout=10.0)


def test_stop_all_keeps_going_when_one_process_will_not_stop(tmp_path: Path, monkeypatch) -> None:
    table = _table()
    first = table.start([PY, "-c", "import time; time.sleep(60)"], tmp_path, dict(os.environ))
    second = table.start([PY, "-c", "import time; time.sleep(60)"], tmp_path, dict(os.environ))
    second_pid = table._get(second).process.pid
    real_stop = procs_mod.stop_process_group
    calls = []

    def flaky(process):
        calls.append(process.pid)
        if len(calls) == 1:
            raise RuntimeError("could not stop the first one")
        real_stop(process)

    monkeypatch.setattr(procs_mod, "stop_process_group", flaky)
    table.stop_all()  # must not raise, and must still reach the second process
    assert len(calls) == 2
    assert _wait(lambda: not _alive(second_pid), timeout=10.0)
    monkeypatch.setattr(procs_mod, "stop_process_group", real_stop)
    table.stop(first)


def test_stop_kills_a_descendant_that_left_the_process_group(tmp_path: Path) -> None:
    """The sandbox starts its command in a new session, outside the group the table signals."""
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    table = _table()
    pid = table.start([PY, "-c", code], tmp_path, dict(os.environ))
    assert _wait(lambda: table.read(pid)[0].strip().isdigit())
    grandchild = int(table.read(pid)[0].strip())
    assert _alive(grandchild)

    table.stop(pid)
    assert _wait(lambda: not _alive(grandchild), timeout=10.0), "the escaped descendant survived the stop"


@needs_sandbox
def test_a_quiet_running_process_says_so_and_each_read_differs(tmp_path: Path, monkeypatch) -> None:
    """A slow test suite prints nothing for a while. Identical empty reads looked like a
    stuck loop to the loop guard and killed a run (2026-11-28); each read must say it is
    still running, and say when, so the results differ."""
    monkeypatch.setattr("faraday_ops.workbench.tools.PROC_READ_WAIT_S", 0.3)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = _ctx(ws)
    reg = ToolRegistry()
    started = reg.call("proc_start", {"argv": ["python3", "-c", "import time; time.sleep(30)"]}, ctx)
    assert started.ok, started.error
    pid = started.data["id"]
    try:
        first = reg.call("proc_read", {"id": pid}, ctx)
        time.sleep(1.1)
        second = reg.call("proc_read", {"id": pid, "since": first.data["next"]}, ctx)
        assert "still running" in first.output and "no new output" in first.output
        assert first.output != second.output, "identical quiet reads trip the loop guard"
        assert first.data["state"] == "running"
    finally:
        reg.call("proc_stop", {"id": pid}, ctx)


@needs_sandbox
def test_a_read_with_output_returns_at_once_without_waiting(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("faraday_ops.workbench.tools.PROC_READ_WAIT_S", 20.0)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = _ctx(ws)
    reg = ToolRegistry()
    pid = reg.call(
        "proc_start", {"argv": ["python3", "-c", "print('hello', flush=True); import time; time.sleep(30)"]}, ctx
    ).data["id"]
    try:
        assert _wait(lambda: "hello" in reg.call("proc_read", {"id": pid}, ctx).output, timeout=10)
        began = time.monotonic()
        result = reg.call("proc_read", {"id": pid}, ctx)
        assert time.monotonic() - began < 5.0
        assert result.data["state"] == "running"
    finally:
        reg.call("proc_stop", {"id": pid}, ctx)
