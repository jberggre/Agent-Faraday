"""`made_things` lists what Faraday made, read-only; `put_for_review` copies chosen things to the review folder."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import config as config_mod
from faraday_ops import plugin_api, session
from faraday_ops.plugin_api import Plugin
from faraday_ops.workbench import made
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
    """Faraday's data folder, its exports folder and an empty review folder, all under tmp_path."""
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


def _seed(world):
    _file(world.data / "designs" / "coaster-80.demo", "SOLID-COASTER", 5)
    _file(world.data / "designs" / "coaster-80.png", "png", 5)
    _file(world.data / "designs" / "coaster-80.md", "notes", 5)
    _file(world.data / "models" / "roach" / "roach.scad", "cube(1);", 2)
    _file(world.data / "models" / "roach" / "roach.demo", "SOLID-ROACH", 2)
    _file(world.data / "models" / "roach" / "roach.png", "png", 2)
    _file(world.exports / "models" / "model-aa11.demo", "SOLID-EXPORT", 1)
    _file(world.exports / "models" / "previews" / "model-aa11.png", "png", 1)
    _file(world.review / "bobble" / "bobble.scad", "cube(2);", 9)


def test_made_things_is_a_read_and_survives_a_private_run():
    registry = ToolRegistry()
    assert registry.spec("made_things").kind == "read"
    private = {d["function"]["name"] for d in registry.tool_definitions({}, private=True)}
    assert "made_things" in private


def test_it_lists_what_was_made_newest_first_with_names_dates_and_paths(world):
    _seed(world)
    result = _call(world, "made_things")
    assert result.ok
    names = [item["name"] for item in result.data["items"]]
    assert names == ["model-aa11", "roach", "coaster-80", "bobble"]
    first = result.data["items"][0]
    assert first["when"][:4].isdigit() and first["source"] == "exports"
    assert any(f["path"].endswith("model-aa11.demo") for f in first["files"])
    assert any(f["path"].endswith("previews/model-aa11.png") for f in first["files"])
    assert str(world.data / "models" / "roach") in result.output
    assert {item["source"] for item in result.data["items"]} == {"exports", "models", "designs", "review"}


def test_it_never_returns_file_contents(world):
    _seed(world)
    result = _call(world, "made_things")
    assert "SOLID" not in result.output and "cube(" not in result.output
    assert "SOLID" not in str(result.data)


def test_words_narrow_the_list_and_a_word_that_matches_nothing_says_so_and_what_there_is(world):
    _seed(world)
    hit = _call(world, "made_things", words="roach")
    assert [i["name"] for i in hit.data["items"]] == ["roach"]
    miss = _call(world, "made_things", words="christmas")
    assert miss.ok and miss.data["items"] == [] and miss.data["total"] == 4
    assert "christmas" in miss.output.lower() and "nothing" in miss.output.lower()
    assert "roach" in miss.output and "coaster-80" in miss.output, "it says what it does have"


def test_a_general_word_like_models_or_prints_does_not_empty_the_list(world):
    _seed(world)
    for words in ("models", "the prints you made", "all my models"):
        assert len(_call(world, "made_things", words=words).data["items"]) == 4


def test_nothing_made_at_all_is_said_plainly_with_the_places_looked_in(world):
    result = _call(world, "made_things")
    assert result.ok and result.data["items"] == []
    assert "nothing" in result.output.lower() and "designs" in result.output and "Review" in result.output


def test_it_is_bounded_and_says_how_many_it_left_out(world):
    for n in range(60):
        _file(world.data / "designs" / f"thing-{n:02d}.demo", "s", n)
    default = _call(world, "made_things")
    assert len(default.data["items"]) == 20 and default.data["total"] == 60
    assert "40 more" in default.output
    assert len(_call(world, "made_things", limit=1000).data["items"]) <= 50


def test_a_link_out_of_the_folders_is_not_followed_and_secrets_are_not_listed(world):
    outside = world.tmp / "outside"
    _file(outside / "private.demo", "SECRET-MESH")
    _file(outside / "note.md", "hidden")
    _file(world.data / "models" / "ok" / "ok.demo", "s")
    (world.data / "models" / "linked").symlink_to(outside, target_is_directory=True)
    (world.data / "models" / "ok" / "escape.demo").symlink_to(outside / "private.demo")
    _file(world.data / "models" / "ok" / ".env", "KEY=1")
    _file(world.data / "models" / "ok" / "id_rsa", "k")
    _file(world.data / "models" / "ok" / "api_token.txt", "t")
    _file(world.data / "models" / "ok" / "server.pem", "t")
    result = _call(world, "made_things")
    assert [i["name"] for i in result.data["items"]] == ["ok"]
    listed = [f["path"] for f in result.data["items"][0]["files"]]
    assert [Path(p).name for p in listed] == ["ok.demo"]
    assert "outside" not in result.output and "SECRET" not in result.output


def test_the_review_folder_setting_is_the_only_place_outside_faraday_it_reads(world):
    _file(world.tmp / "elsewhere" / "thing" / "thing.demo", "s")
    result = _call(world, "made_things")
    assert "thing" not in [i["name"] for i in result.data["items"]]


# --- put_for_review -----------------------------------------------------------------------------


def test_put_for_review_is_a_write_that_says_it_copies():
    registry = ToolRegistry()
    assert registry.spec("put_for_review").kind == "write"
    desc = {d["function"]["name"]: d["function"]["description"] for d in registry.tool_definitions({})}["put_for_review"]
    assert "copies" in desc.lower() and "not move" in desc.lower()


def _preview(world, **args):
    return ToolRegistry().preview("put_for_review", args, _ctx(world))


def test_the_preview_names_every_file_and_the_destination_and_copies_nothing(world):
    _seed(world)
    preview = _preview(world, things=["roach"])
    assert preview.action == "write" and preview.target == str(world.review / "roach")
    for name in ("roach.scad", "roach.demo", "roach.png"):
        assert name in preview.diff
    assert str(world.review / "roach" / "roach.demo") in preview.diff
    assert "copy" in preview.reason.lower() and "not move" in preview.reason.lower()
    assert not (world.review / "roach").exists()


def test_it_copies_one_folder_per_thing_and_leaves_the_originals(world):
    _seed(world)
    result = _call(world, "put_for_review", things=["roach", "coaster-80"])
    assert result.ok, result.error
    assert (world.review / "roach" / "roach.demo").read_text() == "SOLID-ROACH"
    assert (world.review / "coaster-80" / "coaster-80.demo").read_text() == "SOLID-COASTER"
    assert (world.data / "models" / "roach" / "roach.demo").is_file(), "copied, not moved"
    assert "copied" in result.output.lower() and "not moved" in result.output.lower()


def test_an_existing_folder_is_never_overwritten_or_added_to(world):
    _seed(world)
    _file(world.review / "roach" / "mine.txt", "owner's own file")
    result = _call(world, "put_for_review", things=["roach"])
    assert "already" in result.output.lower()
    assert sorted(p.name for p in (world.review / "roach").iterdir()) == ["mine.txt"]
    assert (world.review / "roach" / "mine.txt").read_text() == "owner's own file"


def test_a_thing_already_in_the_review_folder_is_not_copied_onto_itself(world):
    _seed(world)
    result = _call(world, "put_for_review", things=["bobble"])
    assert "already" in result.output.lower()
    assert (world.review / "bobble" / "bobble.scad").read_text() == "cube(2);"


def test_only_made_things_can_be_named_never_a_path(world):
    _seed(world)
    _file(world.tmp / "secret" / "a.demo", "s")
    for bad in ("../secret", str(world.tmp / "secret"), "/etc", "nonesuch"):
        result = _call(world, "put_for_review", things=[bad])
        assert not (world.review / "secret").exists() and not (world.review / "etc").exists()
        assert "not one of the things" in (result.output + result.error).lower()


def test_a_copy_that_is_too_big_is_refused_before_anything_is_written(world, monkeypatch):
    _seed(world)
    monkeypatch.setattr(made, "MAX_COPY_BYTES", 5)
    result = _call(world, "put_for_review", things=["roach"])
    assert not result.ok and "too big" in result.error.lower()
    assert not (world.review / "roach").exists()


def test_it_is_refused_in_an_unattended_run_and_in_a_subagent_run(world):
    _seed(world)
    unattended = ToolRegistry().call("put_for_review", {"things": ["roach"]}, _ctx(world, attended=False))
    assert not unattended.ok and "unattended" in unattended.error.lower()
    sub = ToolRegistry().call("put_for_review", {"things": ["roach"]}, _ctx(world, subagent=True))
    assert not sub.ok
    assert not (world.review / "roach").exists()


def test_the_review_folder_must_sit_in_an_existing_folder_and_not_inside_what_faraday_made(world):
    _seed(world)
    world.cfg["workbench"]["review_folder"] = str(world.tmp / "no" / "deeper" / "Review")
    assert not _call(world, "put_for_review", things=["roach"]).ok
    world.cfg["workbench"]["review_folder"] = str(world.data / "models" / "inside")
    assert not _call(world, "put_for_review", things=["roach"]).ok


def test_the_default_review_folder_is_a_neutral_faraday_review_folder():
    assert made.review_folder({}) == Path("~/Faraday Review").expanduser()


def test_the_designs_catalogue_file_is_not_a_made_thing(world):
    # Found in the first drive: designs/index.json (the record of the designs) was listed and copied as a thing "index".
    _seed(world)
    _file(world.data / "designs" / "index.json", "{}", 1)
    assert "index" not in [i["name"] for i in _call(world, "made_things").data["items"]]
    assert "not one of the things" in (_call(world, "put_for_review", things=["index"]).error).lower()


def test_two_things_with_one_name_must_be_told_apart(world):
    _seed(world)
    _file(world.exports / "models" / "roach.demo", "SOLID-OTHER-ROACH", 1)
    vague = _call(world, "put_for_review", things=["roach"])
    assert "more than one thing is called roach" in (vague.output + vague.error) and not (world.review / "roach").exists()
    exact = _call(world, "put_for_review", things=["models/roach"])
    assert exact.ok and (world.review / "roach" / "roach.scad").exists()
    assert not (world.review / "roach" / "roach.demo").read_text() == "SOLID-OTHER-ROACH"


@pytest.mark.parametrize("limit", ["many", None, [], -3])
def test_an_odd_limit_is_refused_or_bounded(world, limit):
    _seed(world)
    result = _call(world, "made_things", limit=limit)
    assert (not result.ok and "whole number" in result.error) or len(result.data["items"]) >= 1


def test_the_listing_names_the_review_folder_so_the_owners_words_for_it_need_no_search(world):
    _seed(world)
    out = _call(world, "made_things").output
    assert str(world.review) in out
    # an empty listing still says where copies would go
    empty = _call(world, "made_things", words="zzz-nothing").output
    assert str(world.review) in empty


def test_the_copy_result_says_where_the_copies_are_and_how_to_open_them(world):
    _seed(world)
    _file(world.exports / "models" / "model-aa.demo", "S", 1)
    _file(world.exports / "models" / "previews" / "model-aa.png", "p", 1)
    out = _call(world, "put_for_review", things=["model-aa"]).output
    assert str(world.review / "model-aa") in out
    assert "file manager" in out and ".png" in out and "model files" in out and "open" in out


def test_the_system_prompt_names_the_review_folder_and_forbids_hunting_for_it(tmp_path):
    from test_workbench_runtime import make_runtime, wait_for

    from faraday_ops.workbench.model import ModelReply
    from faraday_ops.workbench.runtime import RunRequest

    review = tmp_path / "Review"
    cfg = {"workbench": {"review_folder": str(review)}}
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="done")], cfg=cfg)
    started = runtime.start(RunRequest("move my models to review", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    system = fake.calls[0]["messages"][0]["content"]
    assert str(review) in system
    low = system.lower()
    # the owner's own names for it, the fixed destination, and no search, shell or question about where
    assert not re.search(r"review[_ ]models", low) and "owner" not in low.split("review folder")[1][:40]
    assert "review folder" in low and "on my desktop" in low
    assert "do not search" in low and "do not ask where" in low
    # a made thing sits outside the project on purpose; the project's own instructions do not matter to it
    assert "outside the project" in low
    # how to answer "how do I inspect them": from what the tools showed, no invented steps
    assert "preview" in low and "never invent" in low
    assert "answered in words" in low


def test_the_listing_tool_says_it_also_answers_where_to_find_and_how_to_open_them():
    description = ToolRegistry().spec("made_things").description.lower()
    assert "inspect" in description and "open" in description


def test_no_prompt_or_tool_text_names_the_owners_own_folder(world):
    from faraday_ops.workbench import tool_specs

    texts = [made.review_note(world.cfg), tool_specs.build_specs()["put_for_review"].description]
    for text in texts:
        assert not re.search(r"review[_ ]models", text.lower())
        assert "the owner's" not in text.lower()
