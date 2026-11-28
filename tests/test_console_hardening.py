"""Console, session and CLI review fixes (C4, C5, C9-C14 and the suggestions)."""
from __future__ import annotations

import threading
import time
from typing import Any

from faraday_ops import compact, offload, repl, session

import pytest

# These tests exercise the default data directory, so the suite-wide per-test one is not applied.
pytestmark = pytest.mark.uses_default_data_dir

# --------------------------------------------------------------------------
# C4: compaction never ships the transcript to cloud or a writer by default
# --------------------------------------------------------------------------
SUMMARY_CFG: dict[str, Any] = {
    "offload": {
        "providers": [
            {
                "name": "cloudy",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "openrouter",
                "read_only": True,
            },
            {
                "name": "writer",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "editor",
                "read_only": False,
            },
            {
                "name": "ollama-local",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "local",
                "read_only": True,
            },
        ],
        "chain": ["cloudy", "writer", "ollama-local"],
    },
}


def _chosen(cfg: dict[str, Any], monkeypatch) -> list[str]:
    called: list[str] = []

    def fake_run(cfg_arg, name, prompt, **kwargs):
        called.append(name)
        return {"ok": True, "stdout": "summary"}

    monkeypatch.setattr(offload, "run", fake_run)
    compact.summarise_with(cfg)([{"role": "user", "content": "secret middle"}])
    return called


def test_compaction_summarises_on_a_local_provider_by_default(monkeypatch) -> None:
    assert _chosen(SUMMARY_CFG, monkeypatch) == ["ollama-local"]


def test_compaction_never_picks_a_writer_even_when_cloud_is_allowed(monkeypatch) -> None:
    cfg = {**SUMMARY_CFG, "compaction": {"allow_cloud": True}}
    assert _chosen(cfg, monkeypatch) == ["cloudy"]
    only_writer = {
        "offload": {
            "providers": [SUMMARY_CFG["offload"]["providers"][1]],
            "chain": ["writer"],
        },
        "compaction": {"allow_cloud": True},
    }
    assert _chosen(only_writer, monkeypatch) == []


def test_compaction_without_a_local_provider_sends_nothing(monkeypatch) -> None:
    cfg = {
        "offload": {
            "providers": SUMMARY_CFG["offload"]["providers"][:2],
            "chain": ["cloudy", "writer"],
        }
    }
    assert _chosen(cfg, monkeypatch) == []


# --------------------------------------------------------------------------
# C5: cancel reaches the provider process
# --------------------------------------------------------------------------
def test_a_cancel_reaches_the_provider_and_the_turn_returns(tmp_path, monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def blocking_run(cfg, name, prompt, **kwargs):
        cancel = kwargs.get("cancel")
        seen["cancel"] = cancel
        if cancel is None:
            time.sleep(3.0)
            return {"ok": True, "stdout": "finished anyway"}
        cancel.wait(10.0)
        return {"ok": False, "cancelled": True, "reason": "cancelled", "stdout": ""}

    monkeypatch.setattr(offload, "run", blocking_run)
    monkeypatch.setattr(session, "checkpoint", lambda *a, **k: {"ok": True, "id": "x"})
    monkeypatch.setattr(session, "journal", lambda cfg, record: tmp_path / "j")
    state = repl.ReplState(cfg={"offload": {"providers": [], "chain": []}}, cwd=str(tmp_path))
    state.session.provider = "alpha"
    threading.Timer(0.2, state.cancel.set).start()

    started = time.monotonic()
    outcome = repl.turn(state, "write the thing", summarise=lambda messages: "")
    elapsed = time.monotonic() - started

    assert seen["cancel"] is state.cancel
    assert elapsed < 2.0
    assert outcome["ok"] is False
    assert "cancelled" in outcome["reason"]


# --------------------------------------------------------------------------
# C12: journals rotate, are private, and are read as a bounded tail
# --------------------------------------------------------------------------
def test_a_journal_rotates_past_its_cap_and_is_private(tmp_path, monkeypatch) -> None:
    import json
    import stat

    from faraday_ops import journal

    monkeypatch.setattr(journal, "JOURNAL_MAX_BYTES", 2_000)
    target = tmp_path / "autonomy.jsonl"
    for index in range(60):
        journal.write(target, {"kind": "tick", "n": index, "pad": "x" * 40})
    rotated = tmp_path / "autonomy.jsonl.1"
    assert rotated.is_file()
    assert target.stat().st_size <= 2_000
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(rotated.stat().st_mode) == 0o600
    last = json.loads(target.read_text(encoding="utf-8").splitlines()[-1])
    assert last["n"] == 59


def test_an_existing_loose_journal_is_tightened(tmp_path) -> None:
    import os
    import stat

    from faraday_ops import journal

    target = tmp_path / "autonomy.jsonl"
    target.write_text("", encoding="utf-8")
    os.chmod(target, 0o664)
    journal.write(target, {"kind": "tick"})
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_the_compaction_log_rotates(tmp_path, monkeypatch) -> None:
    from faraday_ops import journal, paths

    monkeypatch.setattr(journal, "JOURNAL_MAX_BYTES", 500)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(compact.knowledge_mod, "Knowledge", None)  # no db in a test
    for _ in range(20):
        compact.lineage({}, {"tokens_before": 1, "tokens_after": 1, "summary": "s" * 60})
    assert (paths.subdir("logs") / (compact.LINEAGE_LOG + ".1")).is_file()
