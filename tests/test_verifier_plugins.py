"""Tests for plugin-provided verifier languages (C5).

A plugin can register a new language with the gate via host.verifier().
The gate must accept it, run its check_fn, and decide pass/fail like a core language.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import plugin_api
from mcp_servers import verifier_gate as vg


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "knowledge.db"


def test_plugin_language_is_verified(db: Path):
    """A fake plugin registers 'demo' language; the gate must verify it."""
    # Create a fake plugin that registers a demo language
    class FakePlugin:
        def setup(self, host: plugin_api.PluginHost) -> None:
            def check_fn(path: Path, artifact_id: str) -> list[vg.Check]:
                # Simple check: file must contain "PASS"
                content = path.read_text(encoding="utf-8")
                if "PASS" in content:
                    return [vg.Check("demo_check", ran=True, ok=True, output="demo passed")]
                return [vg.Check("demo_check", ran=True, ok=False, output="demo failed")]
            
            host.verifier("demo", ".demo", check_fn)
    
    # Register the fake plugin
    registry = plugin_api.Registry()
    host = plugin_api.PluginHost("fake_demo", registry)
    FakePlugin().setup(host)
    registry.verifiers.update(host.staged.get("verifiers", {}))
    
    # Set the active registry
    plugin_api.set_active(registry)
    
    try:
        # Verify a passing artifact
        result = vg.verify_artifact("PASS\n", "demo", db_path=db)
        assert result["verified"] is True
        assert result["next_action"] == "deliver_to_dispatcher"
        assert any(c["tool"] == "demo_check" and c["ran"] and c["ok"] for c in result["checks"])
        
        # Verify a failing artifact
        result = vg.verify_artifact("FAIL\n", "demo", db_path=db)
        assert result["verified"] is False
        assert result["next_action"] == "retry_qwen_coder"
        assert any(c["tool"] == "demo_check" and c["ran"] and not c["ok"] for c in result["checks"])
    finally:
        plugin_api.set_active(None)


def test_unknown_language_is_still_refused(db: Path):
    """With no plugin, 'openscad' is an unknown language and is refused."""
    # Ensure no plugins are active
    plugin_api.set_active(plugin_api.Registry())
    
    result = vg.verify_artifact("cube([10, 10, 10]);\n", "openscad", db_path=db)
    assert result["verified"] is False
    assert result["next_action"] == "reject_unknown_language"
    assert "fails closed" in result["diagnostics"]


def test_core_languages_are_python_powershell_bash():
    """The core table holds exactly those three languages."""
    assert set(vg.LANGUAGES.keys()) == {"python", "powershell", "bash"}