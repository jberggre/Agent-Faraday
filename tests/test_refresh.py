"""Daily upkeep: narrow pruning, and a checkpoint that reports what it did."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import plugin_api, refresh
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
