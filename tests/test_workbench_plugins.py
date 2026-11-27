from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.plugins import PluginRegistry
from faraday_ops.workbench.store import WorkbenchStore


def manifest(**overrides):
    value = {
        "id": "sample-tools",
        "name": "Sample tools",
        "version": "1.0.0",
        "kind": "mcp",
        "entrypoint": "server.py",
        "permissions": ["mcp:read", "read"],
        "env_names": ["SAMPLE_TOKEN"],
        "env": {"SAMPLE_TOKEN": "do-not-return-this"},
    }
    value.update(overrides)
    return value


def registry(tmp_path, **kwargs):
    return PluginRegistry(
        WorkbenchStore(tmp_path / "workbench.db"),
        plugins_dir=tmp_path / "plugins",
        trash_dir=tmp_path / "trash",
        **kwargs,
    )


def source(tmp_path, payload=None):
    directory = tmp_path / "source"
    directory.mkdir(exist_ok=True)
    (directory / "plugin.json").write_text(
        json.dumps(payload or manifest()), encoding="utf-8"
    )
    (directory / "server.py").write_text(
        "raise SystemExit('never imported')\n", encoding="utf-8"
    )
    return directory


def test_a_valid_manifest_is_normalized(tmp_path):
    item = manifest(permissions=["mcp:ops", "read"])
    result = registry(tmp_path).validate(item)
    assert result["id"] == "sample-tools"
    assert result["kind"] == "mcp"
    assert result["permissions"] == ["mcp:ops", "read"]
    assert result["env_names"] == ["SAMPLE_TOKEN"]
    assert "do-not-return-this" not in json.dumps(result)


@pytest.mark.parametrize(
    "payload, code",
    [
        (manifest(id="Bad ID"), "invalid_plugin"),
        (manifest(version="1.0"), "invalid_plugin"),
        (manifest(entrypoint="../escape.py"), "invalid_plugin"),
        (manifest(entrypoint="/absolute.py"), "invalid_plugin"),
        (manifest(kind="python"), "invalid_plugin"),
        (manifest(permissions=["mcp", "shell"]), "permission_denied"),
        (manifest(permissions="mcp"), "invalid_plugin"),
        (manifest(env_names="TOKEN"), "invalid_plugin"),
    ],
)
def test_manifest_validation_refuses_bad_input(tmp_path, payload, code):
    with pytest.raises(WorkbenchError) as exc:
        registry(tmp_path).validate(payload)
    assert exc.value.code == code


def test_install_is_disabled_by_default_and_never_returns_env_values(tmp_path):
    item = registry(tmp_path)
    installed = item.install(source(tmp_path))
    assert installed["plugin"]["enabled"] is False
    assert installed["plugin"]["status"] == "installed"
    assert "do-not-return-this" not in json.dumps(installed)
    listing = item.list()
    assert len(listing["plugins"]) == 1
    assert "do-not-return-this" not in json.dumps(listing)
    assert listing["plugins"][0]["env_names"] == ["SAMPLE_TOKEN"]
    assert (tmp_path / "plugins" / "sample-tools" / "server.py").is_file()


def test_enablement_is_required_for_authorization(tmp_path):
    item = registry(tmp_path)
    item.install(source(tmp_path))
    assert item.authorize("sample-tools", "mcp:read") is False
    item.enable("sample-tools")
    assert item.authorize("sample-tools", "mcp:read") is True
    assert item.authorize("sample-tools", "automation") is False
    item.disable("sample-tools")
    assert item.authorize("sample-tools", "mcp:read") is False


def test_remove_moves_the_directory_to_trash(tmp_path):
    item = registry(tmp_path)
    item.install(source(tmp_path))
    removed = item.remove("sample-tools")
    assert removed["removed"] is True
    assert removed["trashed"]
    assert Path(removed["trashed"]).is_dir()
    assert not (tmp_path / "plugins" / "sample-tools").exists()
    assert item.list()["plugins"] == []


def test_a_symlink_in_the_plugin_is_refused(tmp_path):
    directory = source(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    os.symlink(outside, directory / "linked.txt")
    with pytest.raises(WorkbenchError) as exc:
        registry(tmp_path).install(directory)
    assert exc.value.code == "plugin_symlink_refused"
    assert not (tmp_path / "plugins" / "sample-tools").exists()


def test_install_refuses_duplicate_and_missing_sources(tmp_path):
    item = registry(tmp_path)
    item.install(source(tmp_path))
    with pytest.raises(WorkbenchError) as exc:
        item.install(source(tmp_path))
    assert exc.value.code == "plugin_exists"
    with pytest.raises(WorkbenchError) as exc:
        item.install(tmp_path / "absent")
    assert exc.value.code == "plugin_source_missing"


def test_manifest_path_is_validated_without_importing_it(tmp_path):
    directory = source(tmp_path)
    item = registry(tmp_path)
    result = item.validate(directory / "plugin.json")
    assert result["id"] == "sample-tools"
    with pytest.raises(WorkbenchError):
        item.authorize("sample-tools", "mcp")
