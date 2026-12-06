"""Models made inside a project are listed by made_things and can be put up for review."""
from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import config as config_mod
from faraday_ops import plugin_api, session
from faraday_ops.plugin_api import Plugin
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


def _ep(name, plugin):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


def _demo_plugin(host):
    host.made_kind(".demo", "demo model")


@pytest.fixture(autouse=True)
def demo_kind():
    registry = plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", _demo_plugin))])
    plugin_api.set_active(registry)
    yield registry
    plugin_api.set_active(None)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_EXPORTS", str(tmp_path / "exports"))
    config_mod.data_dir({})
    review = tmp_path / "Review"
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = {"workbench": {"review_folder": str(review)}}
    return type("W", (), {"review": review, "ws": ws, "cfg": cfg})


def _snowflake(world):
    folder = world.ws / "Christmas" / "snowflake"
    folder.mkdir(parents=True)
    (folder / "snowflake.demo").write_text("SOLID-FLAKE")
    (folder / "snowflake.png").write_text("png")
    (folder / "NOTES.md").write_text("notes")
    (world.ws / "src").mkdir()
    (world.ws / "src" / "main.py").write_text("print(1)")
    return folder


def _call(world, name, **args):
    ctx = ToolContext(world.ws, session.Session(perms="manual"), cfg=world.cfg, **args.pop("ctx", {}))
    return ToolRegistry().call(name, args, ctx)


def test_a_project_folder_holding_an_stl_is_listed(world):
    _snowflake(world)
    result = _call(world, "made_things")
    items = [i for i in result.data["items"] if i["source"] == "project"]
    assert [i["name"] for i in items] == ["Christmas/snowflake"]
    assert sorted(Path(f["path"]).name for f in items[0]["files"]) == ["NOTES.md", "snowflake.demo", "snowflake.png"]


def test_a_project_folder_is_copied_to_the_review_folder_under_its_own_path(world):
    _snowflake(world)
    result = _call(world, "put_for_review", things=["Christmas/snowflake"])
    assert result.ok, result.error
    copy = world.review / "Christmas" / "snowflake"
    assert (copy / "snowflake.demo").read_text() == "SOLID-FLAKE"
    assert (copy / "snowflake.png").is_file() and (copy / "NOTES.md").is_file()
    assert (world.ws / "Christmas" / "snowflake" / "snowflake.demo").is_file(), "copied, not moved"


def test_an_absolute_path_inside_the_project_is_accepted_and_one_outside_is_not(world):
    folder = _snowflake(world)
    ok = _call(world, "put_for_review", things=[str(folder)])
    assert ok.ok, ok.error
    assert (world.review / "Christmas" / "snowflake" / "snowflake.demo").is_file()
    outside = world.ws.parent / "elsewhere"
    outside.mkdir()
    (outside / "x.demo").write_text("S")
    bad = _call(world, "put_for_review", things=[str(outside)])
    assert "not one of the things" in (bad.output + bad.error).lower()
    assert not (world.review / "elsewhere").exists()


def test_a_private_run_can_copy_to_the_review_folder(world):
    _snowflake(world)
    result = _call(world, "put_for_review", things=["Christmas/snowflake"], ctx={"private": True})
    assert result.ok, result.error
    assert (world.review / "Christmas" / "snowflake" / "snowflake.demo").is_file()


def test_an_unattended_or_subagent_run_is_still_refused(world):
    _snowflake(world)
    for flags in ({"attended": False}, {"subagent": True}):
        result = _call(world, "put_for_review", things=["Christmas/snowflake"], ctx=flags)
        assert not result.ok
    assert not world.review.exists()


def test_a_half_failed_copy_is_cleaned_up(world, monkeypatch):
    _snowflake(world)
    real = shutil.copy2
    calls = []

    def flaky(src, dst, **kw):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(src, dst, **kw)

    monkeypatch.setattr(shutil, "copy2", flaky)
    result = _call(world, "put_for_review", things=["Christmas/snowflake"])
    assert not result.ok and "disk full" in (result.output + result.error)
    assert not (world.review / "Christmas" / "snowflake").exists()


def test_a_bare_word_is_not_read_as_a_path_from_the_process_folder(world, monkeypatch):
    folder = _snowflake(world)
    monkeypatch.chdir(folder.parent)
    result = _call(world, "put_for_review", things=["snowflake"])
    assert "not one of the things" in (result.output + result.error).lower()
    assert not (world.review / "Christmas" / "snowflake").exists()
