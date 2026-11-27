from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from faraday_ops.control import api


def test_config_summary_does_not_copy_credentials() -> None:
    cfg = {
        "system": {"project_name": "Project Faraday", "organization": "Example Shop LLC"},
        "operator": {
            "site": {
                "command": ["node", "server/server.mjs"],
                "cwd": "/srv/site",
                "url": "http://127.0.0.1:8123/",
                "unit": "faraday-site.service",
            },
            "tunnel": {"provider": "cloudflare", "unit": "faraday-tunnel.service"},
            "telegram": {"bot_token": "do-not-show", "chat_id": "123"},
        },
        "site": {"public_url": "https://example.com"},
        "payments": {"provider": "acme", "api_key": "sk-do-not-show"},
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {"dispatcher": {"model": "gemma4:12b"}},
        },
        "control": {"snapshot_interval_s": 3, "server_token": "do-not-show"},
        "storage": {"sqlite_path": "/var/lib/faraday/knowledge.db"},
        "_source_path": "/repo/config/config.yaml",
    }
    payload = api.config_summary(cfg)
    text = json.dumps(payload)
    assert payload["redacted"] is True
    assert "do-not-show" not in text
    assert "bot_token" not in text
    assert "api_key" not in text
    assert payload["operator"]["site"]["url"] == "http://127.0.0.1:8123/"
    assert payload["models"]["roster"][0]["model"] == "gemma4:12b"


def test_knowledge_counts_are_read_only(tmp_path: Path) -> None:
    db = tmp_path / "knowledge.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE memory_docs (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO memory_docs DEFAULT VALUES")
    conn.commit()
    conn.close()
    before = db.stat().st_size
    cfg = {"storage": {"sqlite_path": str(db)}}
    payload = api.knowledge(cfg)
    assert payload["available"] is True
    assert payload["counts"]["memory_docs"] == 1
    assert db.stat().st_size == before
    assert payload["search"] == []
