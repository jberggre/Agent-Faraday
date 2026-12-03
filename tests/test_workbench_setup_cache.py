"""Cache behaviour for WorkbenchService model probe."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from faraday_ops import budget as budget_mod
from faraday_ops import offload
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.workspaces import WorkspaceService


@pytest.fixture
def ollama():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(reply[0])

        def log_message(self, *_args):
            pass

    seen, reply = [], [json.dumps({"models": [{"name": "small:4b"}, {"name": "plain:latest"}]}).encode()]
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen, reply
    server.shutdown()
    server.server_close()


@pytest.fixture
def workbench(tmp_path: Path, monkeypatch, ollama):
    host, seen, _reply = ollama
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "setup.db")
    store.migrate()
    cfg_data = {"models": {"local_ollama_host": host}, "workbench": {"runtime": {"model": "small:4b"}}}
    monkeypatch.setattr(offload, "providers", lambda _cfg: {})
    monkeypatch.setattr(offload, "provider_health", lambda _cfg: {})
    monkeypatch.setattr(budget_mod, "local_day", lambda _cfg: "2026-01-01")
    monkeypatch.setattr(budget_mod, "load_state", lambda _cfg: {})
    monkeypatch.setattr(budget_mod, "daily_cap", lambda _cfg: 90)
    monkeypatch.setattr(budget_mod, "spent_minutes", lambda _state, _day: 0)
    workbench_svc = WorkbenchService(
        cfg_data,
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )

    def setup():
        return workbench_svc.setup()

    return workbench_svc, store, seen, setup, root


def test_two_setups_within_30s_ask_ollama_once(workbench):
    _, _store, seen, setup, _root = workbench
    setup()
    result = setup()
    assert len(seen) == 1
    assert result["local_models"] == 2


def test_after_30s_it_asks_again(workbench, monkeypatch):
    _, _store, seen, setup, _root = workbench

    now = [1000.0]
    monkeypatch.setattr("faraday_ops.workbench.service._monotonic", lambda: now[0])
    setup()
    assert len(seen) == 1
    now[0] = 1031.0
    setup()
    assert len(seen) == 2


def test_the_database_parts_are_not_cached(workbench, monkeypatch):
    _svc, store, _seen, setup, root = workbench
    result = setup()
    steps = result["steps"]
    assert not steps[1]["done"]

    # Insert a project row the way test_project_and_build_steps_use_stored_rows does
    folder = root / "example"
    folder.mkdir()
    _svc.add_project({"path": str(folder)})
    result2 = setup()
    assert steps[1]["done"] is False
    assert result2["steps"][1]["done"] is True
