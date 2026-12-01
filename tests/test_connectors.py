"""The connector catalog installs a pack and reports what it still needs."""
from __future__ import annotations

import json

from faraday_ops import connectors


def test_the_catalog_has_builtins_and_mcp_entries():
    rows = connectors.load()
    assert any(row.id == "telegram" and row.kind == "builtin" for row in rows)
    assert any(row.id == "notion" and row.kind == "mcp" for row in rows)
    assert all(connectors.ID_RE.match(row.id) for row in rows)


def test_a_builtin_is_already_available():
    result = connectors.install("telegram")
    assert result["ok"] is True
    assert result["status"] == "already_available"


def test_installing_an_mcp_connector_writes_a_pack_and_names_the_missing_env(tmp_path, monkeypatch):
    monkeypatch.setattr(connectors, "plugins_dir", lambda: tmp_path)
    result = connectors.install("notion", environ={})
    assert result["ok"] is True
    assert result["status"] == "installed_disabled"
    assert result["missing_env"] == ["NOTION_TOKEN"]
    manifest = json.loads((tmp_path / "notion" / "plugin.json").read_text())
    assert manifest["kind"] == "mcp"
    assert manifest["id"] == "notion"
    assert (tmp_path / "notion" / "connector.json").is_file()


def test_rows_mark_a_connector_that_needs_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(connectors, "plugins_dir", lambda: tmp_path)
    connectors.install("filesystem", environ={})
    row = next(item for item in connectors.rows(environ={}) if item["id"] == "filesystem")
    assert row["installed"] is True
    assert row["state"] == "needs_setup"
    assert "CONNECTOR_ROOT" in row["missing_env"]


def test_an_unknown_connector_is_refused():
    result = connectors.install("does-not-exist")
    assert result["ok"] is False
    assert result["status"] == 404
