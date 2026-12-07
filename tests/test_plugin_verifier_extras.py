"""A plugin verifier can carry aliases, code suffixes and informational checks (C13)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import plugin_api, rails, runner
from faraday_ops.plugin_api import Plugin
from mcp_servers import verifier_gate as vg


def _ep(name, plugin):
    return SimpleNamespace(name=name, load=lambda: plugin)


def _active(setup):
    reg = plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", setup))])
    assert all(r["ok"] for r in reg.report), reg.report
    plugin_api.set_active(reg)


def _check(path: Path, artifact_id: str):
    return [vg.Check("demo_core", ran=True, ok=True), vg.Check("demo_preview", ran=True, ok=False)]


def _demo(host):
    host.verifier("demolang", ".demo", _check, aliases=("dm",))


def test_a_plugin_alias_maps_a_fence_tag_to_its_language():
    _active(_demo)
    assert runner.artifacts("```dm\nx\n```") == [{"language": "demolang", "code": "x\n"}]
    plugin_api.set_active(plugin_api.Registry())
    assert runner.artifacts("```dm\nx\n```") == [{"language": "dm", "code": "x\n"}]


def test_a_core_alias_wins_over_a_plugin_alias():
    def setup(host):
        host.verifier("demolang", ".demo", _check, aliases=("py",))

    _active(setup)
    assert runner.artifacts("```py\nx\n```") == [{"language": "python", "code": "x\n"}]


def test_the_correction_prompt_lists_plugin_languages():
    _active(_demo)
    assert "python, bash, powershell or demolang" in runner.correction({"reason": "r", "artifacts": []})
    plugin_api.set_active(plugin_api.Registry())
    assert "python, bash or powershell" in runner.correction({"reason": "r", "artifacts": []})


def test_a_plugin_code_suffix_is_scanned_by_rails():
    def setup(host):
        host.verifier("demolang", ".demo", _check, code_suffixes=(".demo",))

    _active(setup)
    patch = rails.dangerous_lines("diff --git a/x.demo b/x.demo\n--- a/x.demo\n+++ b/x.demo\n@@ -1 +1 @@\n-x = 1\n+subprocess.run(cmd, shell=True)\n")
    assert patch
    plugin_api.set_active(plugin_api.Registry())
    assert not rails.dangerous_lines("diff --git a/x.demo b/x.demo\n--- a/x.demo\n+++ b/x.demo\n@@ -1 +1 @@\n-x = 1\n+subprocess.run(cmd, shell=True)\n")
    assert ".py" in rails.CODE_SUFFIXES


def test_an_informational_check_does_not_decide_the_verdict(tmp_path):
    def setup(host):
        host.verifier("demolang", ".demo", _check, informational=("demo_preview",))

    _active(setup)
    result = vg.verify_artifact("x", "demolang", db_path=tmp_path / "k.db")
    assert result["verified"] is True
    assert any(c["tool"] == "demo_preview" and not c["ok"] for c in result["checks"])

    def setup2(host):
        host.verifier("demolang", ".demo", _check)

    _active(setup2)
    assert vg.verify_artifact("x", "demolang", db_path=tmp_path / "k.db")["verified"] is False


def test_informational_names_only_apply_to_their_own_language(tmp_path):
    def setup(host):
        host.verifier("demolang", ".demo", _check, informational=("demo_preview",))
        host.verifier("otherlang", ".other", _check)

    _active(setup)
    assert vg.verify_artifact("x", "otherlang", db_path=tmp_path / "k.db")["verified"] is False
    assert vg.verify_artifact("def broken(:\n", "python", db_path=tmp_path / "k.db")["verified"] is False


def test_a_verifier_with_no_extras_still_registers():
    def setup(host):
        host.verifier("demolang", ".demo", _check)

    _active(setup)
    assert vg.languages()["demolang"] == (".demo", _check)


def test_empty_alias_or_suffix_values_are_refused():
    with pytest.raises(plugin_api.PluginError):
        plugin_api.PluginHost("demo", plugin_api.Registry()).verifier("demolang", ".demo", _check, aliases=("",))
    with pytest.raises(plugin_api.PluginError):
        plugin_api.PluginHost("demo", plugin_api.Registry()).verifier("demolang", ".demo", _check, code_suffixes=("demo",))
    with pytest.raises(plugin_api.PluginError):
        plugin_api.PluginHost("demo", plugin_api.Registry()).verifier("demolang", ".demo", _check, informational=("",))