"""Daily upkeep: narrow pruning, and a checkpoint that reports what it did."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from faraday_ops import cloud_memory, plugin_api, refresh
from faraday_ops.knowledge import Knowledge
from faraday_ops.plugin_api import Plugin

NOW = 1_800_000_000.0


def _ep(name, plugin):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


def _demo_plugin(host):
    host.made_kind(".demo", "demo model")


@pytest.fixture()
def demo_kind():
    registry = plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", _demo_plugin))])
    plugin_api.set_active(registry)
    yield registry
    plugin_api.set_active(None)


def age(path: Path, hours: float) -> None:
    stamp = NOW - hours * 3600.0
    os.utime(path, (stamp, stamp))


def test_only_gate_scratch_files_are_pruned(tmp_path: Path):
    stale = tmp_path / "faraday-verify-abc.py"
    fresh = tmp_path / "faraday-verify-def.py"
    foreign = tmp_path / "someone-elses-work.txt"
    for path in (stale, fresh, foreign):
        path.write_text("x", encoding="utf-8")
    age(stale, 30)
    age(fresh, 0)
    age(foreign, 300)

    removed = refresh.prune_artifacts(tmp_path, now=NOW)

    assert removed == [stale]
    assert fresh.exists()
    assert foreign.exists(), "another program's file must never be deleted"


def test_pruning_does_not_descend_into_directories(tmp_path: Path):
    nested = tmp_path / "faraday-verify-dir"
    nested.mkdir()
    age(nested, 300)
    assert refresh.prune_artifacts(tmp_path, now=NOW) == []
    assert nested.is_dir()


def test_previews_with_a_delivered_model_are_kept(tmp_path: Path, demo_kind):
    models = tmp_path / "models"
    previews = models / "previews"
    previews.mkdir(parents=True)
    kept = previews / "model-abc.png"
    orphan = previews / "model-gone.png"
    recent = previews / "model-new.png"
    for path in (kept, orphan, recent):
        path.write_text("png", encoding="utf-8")
    (models / "model-abc.demo").write_text("solid", encoding="utf-8")
    age(kept, 240)
    age(orphan, 240)
    age(recent, 2)

    removed = refresh.prune_previews(previews, models_dir=models, now=NOW)

    assert removed == [orphan]
    assert kept.exists()
    assert recent.exists()


def test_run_checkpoints_and_reports_absent_database(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    exports = tmp_path / "exports"
    stale = scratch / "faraday-verify-zzz.py"
    stale.write_text("x", encoding="utf-8")
    age(stale, 48)

    report = refresh.run(db_path=tmp_path / "absent.db", tmp_dir=scratch, exports_dir=exports, now=NOW)

    assert report["ok"] is True
    assert report["database"]["status"] == "absent"
    assert report["pruned"]["scratch"] == [stale.name]
    assert "database absent" in refresh.snapshot_report(report)


def test_run_checkpoints_a_real_database(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    db = tmp_path / "knowledge.db"
    with Knowledge(db) as knowledge:
        knowledge.add_rule("python_style", "Compile before delivering any generated script")
    with sqlite3.connect(db):
        pass

    report = refresh.run(db_path=db, tmp_dir=tmp_path, exports_dir=tmp_path / "exports", now=NOW)

    assert report["ok"] is True
    assert report["database"]["rules"] == 1
    assert report["database"]["checkpoint"]["checkpointed"] >= 0


def test_run_extracts_sessions_when_enabled_and_skips_by_default_for_explicit_db(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    kb_path = tmp_path / "knowledge.db"
    wb_path = tmp_path / "workbench.db"
    with Knowledge(kb_path):
        pass
    with sqlite3.connect(wb_path) as conn:
        conn.executescript(
            """
            CREATE TABLE runs (id TEXT PRIMARY KEY, session_id TEXT, prompt TEXT, status TEXT, updated_at TEXT);
            CREATE TABLE run_events (run_id TEXT, seq INTEGER, kind TEXT, data TEXT);
            """
        )
        conn.execute(
            "INSERT INTO runs (id, session_id, prompt, status, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("r1", "s1", "Use 8080 for llama-swap.", "succeeded", "2026-12-08T10:00:00Z"),
        )
        conn.execute(
            "INSERT INTO run_events (run_id, seq, kind, data) VALUES (?, ?, ?, ?)",
            (
                "r1",
                1,
                "run.done",
                '{"text": "Configured llama-swap on port 8080 as the local OpenAI backend."}',
            ),
        )

    # This test counts extraction calls; cleaning has its own tests, so keep it out of the count.
    monkeypatch.setattr(refresh.cloud_memory, "refresh", lambda *args, **kwargs: {"ok": True})
    calls = 0

    def fake_client(system_prompt: str, user_prompt: str) -> str:
        nonlocal calls
        calls += 1
        del system_prompt, user_prompt
        return (
            '{"facts": [{"kind": "decision", "topic": "llama-swap", '
            '"content": "llama-swap listens on port 8080.", "entity": "llama-swap"}]}'
        )

    skipped = refresh.run(
        db_path=kb_path,
        workbench_db=wb_path,
        tmp_dir=tmp_path,
        exports_dir=tmp_path / "exports",
        extract_client=fake_client,
        now=NOW,
    )
    assert "session_extract" not in skipped
    assert calls == 0

    ran = refresh.run(
        cfg={"data_dir": str(tmp_path / "data")},
        db_path=kb_path,
        workbench_db=wb_path,
        tmp_dir=tmp_path,
        exports_dir=tmp_path / "exports",
        extract_sessions=True,
        extract_client=fake_client,
        now=NOW,
    )
    assert ran["ok"] is True
    assert ran["session_extract"]["written"] == 1
    assert calls == 1
    assert "extracted 1 memory fact(s)" in refresh.snapshot_report(ran)


def test_refresh_skips_cleaning_when_extraction_is_off(tmp_path: Path, monkeypatch):
    """cloud_memory.refresh must not be called when extract_sessions is False."""
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    db = tmp_path / "knowledge.db"
    with sqlite3.connect(db):
        pass

    calls = []
    original_refresh = cloud_memory.refresh

    def spy_refresh(*args, **kwargs):
        calls.append((args, kwargs))
        return original_refresh(*args, **kwargs)

    monkeypatch.setattr(cloud_memory, "refresh", spy_refresh)

    refresh.run(
        db_path=db,
        tmp_dir=tmp_path,
        exports_dir=tmp_path / "exports",
        extract_sessions=False,
        now=NOW,
    )
    assert calls == [], "cloud_memory.refresh must not be called when extraction is off"


def test_refresh_passes_its_client_to_cleaning(tmp_path: Path, monkeypatch):
    """When extract_sessions=True and extract_client is given, cloud_memory.refresh gets that client."""
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    db = tmp_path / "knowledge.db"
    with sqlite3.connect(db):
        pass

    fake_client = MagicMock()
    calls = []
    original_refresh = cloud_memory.refresh

    def spy_refresh(*args, **kwargs):
        calls.append((args, kwargs))
        return original_refresh(*args, **kwargs)

    monkeypatch.setattr(cloud_memory, "refresh", spy_refresh)

    refresh.run(
        db_path=db,
        tmp_dir=tmp_path,
        exports_dir=tmp_path / "exports",
        extract_sessions=True,
        extract_client=fake_client,
        now=NOW,
    )
    assert len(calls) == 1
    _, kwargs = calls[0]
    assert kwargs.get("client") is fake_client
