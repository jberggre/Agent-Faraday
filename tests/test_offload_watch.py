"""The watch log follows real helper runs without becoming part of their result."""
from __future__ import annotations

import contextlib
import sys
import threading
import time
from pathlib import Path

from faraday_ops import gpu as gpu_mod
from faraday_ops import offload, watchlog

PY = sys.executable

BATCH_SCRIPT = """\
import sys, time
print('OUT-ONE', flush=True)
print('ERR-ONE', file=sys.stderr, flush=True)
time.sleep(0.6)
print('OUT-TWO', flush=True)
print(sys.argv[1], flush=True)
"""

RETRY_SCRIPT = """\
import sys
from pathlib import Path
state = Path(sys.argv[2])
if not state.exists():
    state.write_text('1')
    print('EPROTO: TLS handshake failed', file=sys.stderr, flush=True)
    sys.exit(2)
print('RETRY-OK', flush=True)
"""

TUI_SCRIPT = """\
import sys, time
line = sys.stdin.readline()
marker = line.split('print exactly ')[1].split(' on its own line')[0]
print('\\x1b[31mTTY-PAINT\\x1b[0m', flush=True)
print(marker, flush=True)
time.sleep(0.4)
"""


def script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def make_cfg(tmp_path: Path, *, watch: str | None = "log", **node) -> dict:
    root = {
        "enabled": True,
        "cwd_roots": [str(tmp_path)],
        "providers": [
            {
                "name": "fake",
                "mode": "batch",
                "command": [PY, str(script(tmp_path, "fake_helper.py", BATCH_SCRIPT)), "{prompt}"],
                "timeout_s": 10,
            }
        ],
    }
    if watch is not None:
        root["watch"] = watch
    root.update(node)
    return {"data_dir": str(tmp_path), "offload": root}


def logs(tmp_path: Path) -> list[Path]:
    directory = tmp_path / "watch"
    return sorted(directory.glob("*.log")) if directory.is_dir() else []


def run(cfg: dict, tmp_path: Path, provider: str = "fake", prompt: str = "fix the manifold", **kwargs):
    kwargs.setdefault("cwd", str(tmp_path))
    kwargs.setdefault("log_dir", tmp_path / "logs")
    return offload.run(cfg, provider, prompt, **kwargs)


def test_batch_stdout_and_stderr_reach_the_log_while_still_running(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = make_cfg(tmp_path, watch="log", store_prompt=False)
    holder: dict[str, dict] = {}
    worker = threading.Thread(
        target=lambda: holder.update(result=run(cfg, tmp_path)), daemon=True
    )
    worker.start()

    partial = ""
    arrived_before_exit = False
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        files = logs(tmp_path)
        if files:
            partial = files[0].read_text(encoding="utf-8")
            if "OUT-ONE" in partial and "[stderr] ERR-ONE" in partial:
                arrived_before_exit = "result" not in holder
                break
        time.sleep(0.02)
    worker.join(timeout=10)

    assert "OUT-ONE" in partial and "[stderr] ERR-ONE" in partial, partial
    assert arrived_before_exit, "both lines must arrive before the helper exits"
    result = holder["result"]
    assert result["ok"] is True, result["reason"]
    final = logs(tmp_path)[0].read_text(encoding="utf-8")
    assert "OUT-TWO" in final
    assert "[faraday: exit=0 duration=" in final


def test_batch_log_redacts_secrets_and_the_prompt_body(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    secrets = tmp_path / "secrets.env"
    secrets.write_text("FAKE_TOKEN=sk_live_secret_42\n", encoding="utf-8")
    cfg = make_cfg(tmp_path, secrets_file=str(secrets), store_prompt=False)
    cfg["offload"]["providers"][0]["command"] = [
        PY, "-c", "import sys; print('key=sk_live_secret_42'); print(sys.argv[1])", "{prompt}"
    ]
    prompt = "fix the manifold " + "customer detail " * 12 + "SENTINEL-BODY-DO-NOT-LOG"

    result = run(cfg, tmp_path, prompt=prompt)

    assert result["ok"] is True, result["reason"]
    text = logs(tmp_path)[0].read_text(encoding="utf-8")
    assert "sk_live_secret_42" not in text
    assert "SENTINEL-BODY-DO-NOT-LOG" not in text
    assert "[redacted]" in text


def test_tty_mirror_is_the_cleaned_text(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    tui = script(tmp_path, "fake_tui.py", TUI_SCRIPT)
    cfg = make_cfg(tmp_path, watch="log", providers=[
        {
            "name": "tui",
            "mode": "tty",
            "command": [PY, str(tui)],
            "startup_s": 0.05,
            "idle_s": 2,
            "timeout_s": 10,
            "done_marker": "TTY-FINISHED",
        }
    ])

    result = run(cfg, tmp_path, provider="tui")

    assert result["ok"] is True, result["reason"]
    text = logs(tmp_path)[0].read_text(encoding="utf-8")
    assert "TTY-PAINT" in text
    assert "\x1b" not in text
    assert "[faraday: exit=" in text


def test_retries_append_to_the_same_log_and_leave_one_footer(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(offload, "TRANSIENT_BACKOFF_S", (0, 0))
    retry = script(tmp_path, "retry_helper.py", RETRY_SCRIPT)
    cfg = make_cfg(tmp_path, watch="log", providers=[
        {
            "name": "fake",
            "mode": "batch",
            "command": [PY, str(retry), "{prompt}", str(tmp_path / "attempt.state")],
            "timeout_s": 10,
        }
    ])

    result = run(cfg, tmp_path)

    assert result["ok"] is True, result["reason"]
    assert result.get("retries") == 1
    files = logs(tmp_path)
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "EPROTO" in text and "RETRY-OK" in text
    assert "retry attempt=2" in text
    assert text.count("[faraday: exit=") == 1


def test_no_log_is_opened_for_dry_run_blocked_or_missing_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = make_cfg(tmp_path, watch="log")

    assert run(cfg, tmp_path, dry_run=True)["ok"] is True
    assert logs(tmp_path) == []

    blocked = make_cfg(tmp_path, watch="log", providers=[{
        **cfg["offload"]["providers"][0], "name": "blocked", "blocked_reason": "terms forbid it"
    }])
    assert run(blocked, tmp_path, provider="blocked")["ok"] is False
    assert logs(tmp_path) == []

    need_key = make_cfg(tmp_path, watch="log", providers=[{
        **cfg["offload"]["providers"][0], "name": "needs-key", "env_allow": ["NEVER_SET_XYZ"]
    }])
    assert "missing_env" in run(need_key, tmp_path, provider="needs-key", env={})["reason"]
    assert logs(tmp_path) == []


def test_a_failed_daily_cap_and_a_gpu_refusal_write_nothing(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    capped = make_cfg(tmp_path, watch="log", max_runs_per_day=1)
    assert run(capped, tmp_path)["ok"] is True
    before = logs(tmp_path)
    assert "daily_cap_reached" in run(capped, tmp_path)["reason"]
    assert logs(tmp_path) == before

    @contextlib.contextmanager
    def refused(*args, **kwargs):
        raise gpu_mod.GpuRefused("lease held")
        yield

    monkeypatch.setattr(gpu_mod, "local_model_lease", refused)
    local = make_cfg(tmp_path, watch="log", providers=[{
        **capped["offload"]["providers"][0], "name": "local", "family": "local"
    }])
    local["offload"]["max_runs_per_day"] = 0
    output = run(local, tmp_path, provider="local")
    assert "gpu lease" in output["reason"]
    assert len(logs(tmp_path)) == len(before)


def test_a_failing_log_writer_never_changes_the_result(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = make_cfg(tmp_path, watch="log")
    monkeypatch.setattr(watchlog.WatchLog, "append", lambda *a, **k: (_ for _ in ()).throw(OSError("disk gone")))
    monkeypatch.setattr(watchlog.WatchLog, "finish", lambda *a, **k: (_ for _ in ()).throw(OSError("disk gone")))

    result = run(cfg, tmp_path)

    assert result["ok"] is True, result["reason"]
    assert "OUT-ONE" in result["stdout"] and "OUT-TWO" in result["stdout"]


def test_watch_off_writes_nothing(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = make_cfg(tmp_path, watch=None)

    result = run(cfg, tmp_path)

    assert result["ok"] is True, result["reason"]
    assert result["streaming"] is False
    assert not (tmp_path / "watch").exists()
