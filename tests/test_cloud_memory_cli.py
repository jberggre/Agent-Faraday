from __future__ import annotations

import json

import pytest

from faraday_ops import cli
from faraday_ops import config as config_mod
from faraday_ops import memoryfiles
from faraday_ops import refresh as refresh_mod
from faraday_ops import cloud_memory
from faraday_ops.knowledge import Knowledge


@pytest.fixture(autouse=True)
def hermetic(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "home").mkdir()
    fhome = tmp_path / "fhome"
    fhome.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_HOME", str(fhome))
    monkeypatch.setattr(config_mod, "REPO_ROOT", repo)
    monkeypatch.setattr(config_mod, "load", lambda path=None: {})
    memoryfiles.write("USER.md", "Prefers short answers.", home=fhome)
    memoryfiles.write("MEMORY.md", "Box runs Linux.", home=fhome)
    return repo


def run(*argv):
    return cli.main(["memory", *argv])


def test_memory_clean_flag_runs_refresh_without_limit(monkeypatch, capsys):
    recorded = {}

    def fake_refresh(cfg, db_path, *, limit=None, client=None):
        recorded["cfg"] = cfg
        recorded["db_path"] = db_path
        recorded["limit"] = limit
        return {"cleaned": 2, "dropped": 0, "current": 1, "remaining": 0, "error": ""}

    monkeypatch.setattr(cloud_memory, "refresh", fake_refresh)
    monkeypatch.setattr(cli.knowledge_mod, "database_path", lambda: "/tmp/k.db")
    assert run("--clean") == 0
    assert recorded["limit"] is None
    data = json.loads(capsys.readouterr().out)
    assert data["cleaned"] == 2


def test_memory_clean_flag_fails_on_error(monkeypatch, capsys):
    monkeypatch.setattr(
        cloud_memory,
        "refresh",
        lambda cfg, db_path, *, limit=None, client=None: {
            "cleaned": 0,
            "dropped": 0,
            "current": 0,
            "remaining": 0,
            "error": "model down",
        },
    )
    monkeypatch.setattr(cli.knowledge_mod, "database_path", lambda: "/tmp/k.db")
    assert run("--clean") == 1
    data = json.loads(capsys.readouterr().out)
    assert data["error"] == "model down"


def test_memory_trust_flag_prints_status(monkeypatch, capsys):
    monkeypatch.setattr(cloud_memory, "status", lambda cfg, db_path: {"machine_trust": "cleaned"})
    monkeypatch.setattr(cli.knowledge_mod, "database_path", lambda: "/tmp/k.db")
    assert run("--trust") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["machine_trust"] == "cleaned"


def test_status_reports_seats_and_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "faraday_ops.workbench.model.resolve_api_key",
        lambda cfg, env_name: "k",
    )
    cfg = {
        "seats": {
            "chat_providers": {
                "a": {"provider": "openai", "memory_trust": "cleaned", "api_key_env": "X"},
                "b": {"provider": "ollama"},
            }
        }
    }
    db = tmp_path / "knowledge.db"
    with Knowledge(db) as knowledge:
        knowledge.put_clean(
            "doc:1",
            kind="doc",
            persona_scope="both",
            source_hash="h1",
            topic="t1",
            content="clean text",
            status="ok",
            reason="",
            model="m",
        )
        knowledge.put_clean(
            "doc:2",
            kind="doc",
            persona_scope="both",
            source_hash="h2",
            topic="t2",
            content="raw",
            status="dropped",
            reason="pattern: email",
            model="m",
        )
    report = cloud_memory.status(cfg, db)
    assert report["machine_trust"] == "cleaned"
    seats = {s["name"]: s for s in report["seats"]}
    assert seats["a"]["trust"] == "cleaned"
    assert seats["a"]["usable"] is True
    assert seats["b"]["name"] == "b"
    assert isinstance(report["clean"]["ok"], int)
    assert isinstance(report["clean"]["dropped"], int)
    assert isinstance(report["clean"]["stale"], int)
    assert report["clean"]["ok"] == 1
    assert report["clean"]["dropped"] == 1
    assert isinstance(report["last_cleaned"], str)
    assert report["last_cleaned"] != ""


def test_nightly_refresh_cleans_after_extraction(tmp_path, monkeypatch):
    db = tmp_path / "knowledge.db"
    Knowledge(db).close()
    recorded = {}

    def fake_refresh(cfg, db_path, *, limit=None, client=None):
        recorded["limit"] = limit
        recorded["db_path"] = db_path
        return {"cleaned": 1, "dropped": 0, "current": 0, "remaining": 0, "error": ""}

    monkeypatch.setattr(cloud_memory, "refresh", fake_refresh)
    monkeypatch.setattr(
        refresh_mod.session_extract,
        "extract_completed_sessions",
        lambda *args, **kwargs: {"ok": True, "written": 0},
    )
    report = refresh_mod.run(db_path=db, exports_dir=tmp_path / "exports", tmp_dir=tmp_path, extract_sessions=True)
    assert recorded["limit"] == 40
    assert report["cloud_memory"]["cleaned"] == 1


def test_nightly_refresh_cloud_memory_failure_does_not_stop(tmp_path, monkeypatch):
    db = tmp_path / "knowledge.db"
    Knowledge(db).close()

    def boom(cfg, db_path, *, limit=None, client=None):
        raise RuntimeError("model down")

    monkeypatch.setattr(cloud_memory, "refresh", boom)
    monkeypatch.setattr(
        refresh_mod.session_extract,
        "extract_completed_sessions",
        lambda *args, **kwargs: {"ok": True, "written": 0},
    )
    report = refresh_mod.run(db_path=db, exports_dir=tmp_path / "exports", tmp_dir=tmp_path, extract_sessions=True)
    assert report["ok"] is True
    assert report["cloud_memory"]["ok"] is False
    assert "model down" in report["cloud_memory"]["error"]
