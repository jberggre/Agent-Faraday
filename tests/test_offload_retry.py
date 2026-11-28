"""A transient network failure inside a provider is retried; a real failure is not."""

from __future__ import annotations

import sys
from pathlib import Path

from faraday_ops import offload
from test_offload import make_cfg

PY = sys.executable

SCRIPT = r"""
import pathlib, sys
counter = pathlib.Path(sys.argv[1])
calls = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(calls))
mode = sys.argv[2]
prompt = sys.argv[3]
if mode == "flaky" and calls == 1:
    sys.stderr.write("Error: EPROTO: The TLS handshake failed. Does the server speak TLS?\n")
    sys.exit(1)
if mode == "always":
    sys.stderr.write("Error: ECONNRESET\n")
    sys.exit(1)
if mode == "broken":
    sys.stderr.write("SyntaxError: invalid syntax\n")
    sys.exit(1)
print(prompt)
"""


def _cfg(tmp_path: Path, mode: str) -> tuple[dict, Path]:
    counter = tmp_path / "calls.txt"
    provider = {
        "name": "flaky",
        "mode": "batch",
        "command": [PY, "-c", SCRIPT, str(counter), mode, "{prompt}"],
        "timeout_s": 10,
    }
    return make_cfg(tmp_path, providers=[provider]), counter


def _run(cfg: dict, tmp_path: Path, prompt: str = "do the task") -> dict:
    return offload.run(cfg, "flaky", prompt, cwd=str(tmp_path), log_dir=tmp_path / "logs")


def test_a_tls_failure_is_retried_and_the_retry_is_told_about_partial_work(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(offload, "TRANSIENT_BACKOFF_S", (0.0, 0.0))
    cfg, counter = _cfg(tmp_path, "flaky")
    result = _run(cfg, tmp_path)
    assert result["ok"], result["reason"]
    assert result["retries"] == 1
    assert counter.read_text() == "2"
    assert "do the task" in result["stdout"]
    assert "stopped on a network error" in result["stdout"]


def test_a_real_failure_is_not_retried(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(offload, "TRANSIENT_BACKOFF_S", (0.0, 0.0))
    cfg, counter = _cfg(tmp_path, "broken")
    result = _run(cfg, tmp_path)
    assert not result["ok"]
    assert counter.read_text() == "1"
    assert result.get("retries", 0) == 0


def test_a_persistent_outage_gives_up_after_the_bounded_retries(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(offload, "TRANSIENT_BACKOFF_S", (0.0, 0.0))
    cfg, counter = _cfg(tmp_path, "always")
    result = _run(cfg, tmp_path)
    assert not result["ok"]
    assert counter.read_text() == "3"
    assert result["retries"] == 2


def test_the_first_prompt_is_unchanged_when_nothing_fails(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(offload, "TRANSIENT_BACKOFF_S", (0.0, 0.0))
    cfg, counter = _cfg(tmp_path, "ok")
    result = _run(cfg, tmp_path)
    assert result["ok"] and counter.read_text() == "1"
    assert "network error" not in result["stdout"]
