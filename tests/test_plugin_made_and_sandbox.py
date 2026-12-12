"""Plugins name gallery file kinds and sandbox binds; core drops model-specific extensions and env."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import config as config_mod
from faraday_ops import plugin_api, refresh
from faraday_ops.plugin_api import Plugin
from faraday_ops.workbench import sandbox
from faraday_ops.workbench.tools import ToolContext, ToolRegistry
from faraday_ops import session


def _ep(name, plugin):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


def _demo_plugin(host):
    host.made_kind(".demo", "demo model")


@pytest.fixture()
def demo_registry():
    registry = plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", _demo_plugin))])
    plugin_api.set_active(registry)
    yield registry
    plugin_api.set_active(None)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    exports = tmp_path / "exports"
    monkeypatch.setenv("FARADAY_EXPORTS", str(exports))
    data = config_mod.data_dir({})
    review = tmp_path / "Review"
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = {"workbench": {"review_folder": str(review)}}
    return type("W", (), {"data": data, "exports": exports, "review": review, "ws": ws, "cfg": cfg, "tmp": tmp_path})


def _file(path: Path, text: str = "x", age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    when = time.time() - age_days * 86400
    os.utime(path, (when, when))
    return path


def _ctx(world, **kw) -> ToolContext:
    return ToolContext(world.ws, session.Session(perms="manual"), cfg=world.cfg, **kw)


def _call(world, name, **args):
    return ToolRegistry().call(name, args, _ctx(world))


def test_gallery_collects_a_plugin_file_kind(world, demo_registry):
    # A project folder holding a.demo is found the way a model folder was found before.
    folder = world.ws / "project" / "thing"
    _file(folder / "a.demo", "DEMO")
    _file(folder / "notes.md", "notes")
    result = _call(world, "made_things")
    assert result.ok
    names = [i["name"] for i in result.data["items"]]
    assert "project/thing" in names
    item = next(i for i in result.data["items"] if i["name"] == "project/thing")
    assert any(f["path"].endswith("a.demo") for f in item["files"])

    # exports/models with previews/<name>.png is found the way model exports were.
    _file(world.exports / "models" / "model-aa11.demo", "DEMO-EXPORT", 1)
    _file(world.exports / "models" / "previews" / "model-aa11.png", "png", 1)
    result = _call(world, "made_things")
    names = [i["name"] for i in result.data["items"]]
    assert "model-aa11" in names
    item = next(i for i in result.data["items"] if i["name"] == "model-aa11")
    assert any(f["path"].endswith("model-aa11.demo") for f in item["files"])
    assert any(f["path"].endswith("previews/model-aa11.png") for f in item["files"])


def test_gallery_ignores_unregistered_model_suffixes(world):
    plugin_api.set_active(None)
    folder = world.ws / "project" / "thing"
    _file(folder / "a.aux", "SOLID")
    result = _call(world, "made_things")
    assert result.ok
    names = [i["name"] for i in result.data["items"]]
    assert "project/thing" not in names


def test_refresh_keeps_previews_of_plugin_kinds(tmp_path, demo_registry):
    models = tmp_path / "models"
    previews = models / "previews"
    previews.mkdir(parents=True)
    kept = previews / "model-abc.png"
    orphan = previews / "model-gone.png"
    for path in (kept, orphan):
        path.write_text("png", encoding="utf-8")
    (models / "model-abc.demo").write_text("DEMO", encoding="utf-8")
    now = 1_800_000_000.0
    os.utime(kept, (now - 240 * 3600, now - 240 * 3600))
    os.utime(orphan, (now - 240 * 3600, now - 240 * 3600))

    removed = refresh.prune_previews(previews, models_dir=models, now=now)
    assert removed == [orphan]
    assert kept.exists()

    # With no plugin, a model-backed preview is not kept.
    plugin_api.set_active(None)
    (models / "model-aux.aux").write_text("solid", encoding="utf-8")
    aux_preview = previews / "model-aux.png"
    aux_preview.write_text("png", encoding="utf-8")
    os.utime(aux_preview, (now - 240 * 3600, now - 240 * 3600))
    removed = refresh.prune_previews(previews, models_dir=models, now=now)
    assert aux_preview in removed


def test_sandbox_mounts_plugin_binds(tmp_path, demo_registry, monkeypatch):
    monkeypatch.setattr(sandbox, "_on_darwin", lambda: False)  # bubblewrap's options; macOS: test_sandbox_macos
    # Use a path outside the workspace so the sandbox mounts it
    lib = tmp_path.parent / "plugin-libs"
    lib.mkdir(exist_ok=True)

    def bind_plugin(host):
        host.sandbox_bind(lib, env={"DEMOPATH": str(lib)})

    registry = plugin_api.load_plugins({}, entry_points=[_ep("binder", Plugin("binder", bind_plugin))])
    plugin_api.set_active(registry)
    try:
        cmd = sandbox.wrap(["echo", "hi"], tmp_path, "workspace-write")
        # The plugin bind appears as --ro-bind <lib> <lib>
        assert "--ro-bind" in cmd
        # Find the plugin bind by looking for the lib path
        idx = None
        for i, arg in enumerate(cmd):
            if arg == "--ro-bind" and i + 2 < len(cmd) and cmd[i + 1] == str(lib):
                idx = i
                break
        assert idx is not None, f"plugin bind not found in {cmd}"
        assert cmd[idx + 1] == str(lib) and cmd[idx + 2] == str(lib)
        assert "--setenv" in cmd
        sidx = cmd.index("--setenv")
        assert cmd[sidx + 1] == "DEMOPATH" and cmd[sidx + 2] == str(lib)
    finally:
        plugin_api.set_active(None)

    # A path that does not exist is skipped.
    missing = tmp_path / "no-such-dir"

    def bind_missing(host):
        host.sandbox_bind(missing, env={"NOPE": str(missing)})

    registry2 = plugin_api.load_plugins({}, entry_points=[_ep("miss", Plugin("miss", bind_missing))])
    plugin_api.set_active(registry2)
    try:
        cmd = sandbox.wrap(["echo", "hi"], tmp_path, "workspace-write")
        assert str(missing) not in cmd
    finally:
        plugin_api.set_active(None)


def test_sandbox_has_no_openscad_mount(tmp_path):
    plugin_api.set_active(plugin_api.Registry())
    try:
        cmd = sandbox.wrap(["echo", "hi"], tmp_path, "workspace-write")
        assert "OPENSCADPATH" not in cmd
    finally:
        plugin_api.set_active(None)