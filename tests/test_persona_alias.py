"""An earlier persona name that is still saved or typed selects Sparky; nothing it saved breaks."""
from __future__ import annotations

from pathlib import Path

import yaml

from faraday_ops import agents as agents_mod
from faraday_ops import brief, eye_mood, notify
from faraday_ops import config as config_mod
from faraday_ops.cli import build_parser
from faraday_ops.face_settings import get_face_setting
from faraday_ops.knowledge import Knowledge
from faraday_ops.persona_names import canonical_persona, canonical_text
from faraday_ops.workbench.store import validate_preferences

OLD = "buddy"  # LEGACY-ALIAS


def test_old_name_maps_to_sparky_and_other_values_are_untouched():
    assert canonical_persona(OLD) == "sparky"
    assert canonical_persona(OLD.upper()) == "sparky"
    assert canonical_persona("vesper") == "vesper"
    assert canonical_persona(None) is None
    assert canonical_text(f"/wallpaper {OLD}") == "/wallpaper sparky"
    assert canonical_text("/nebula on") == "/nebula on"


def test_ui_face_setting_and_env_accept_the_old_name(monkeypatch):
    monkeypatch.delenv("FARADAY_FACE", raising=False)
    assert get_face_setting({"ui": {"face": OLD}}) == "sparky"
    monkeypatch.setenv("FARADAY_FACE", OLD)
    assert get_face_setting() == "sparky"


def test_saved_wallpaper_preference_accepts_the_old_name():
    assert validate_preferences({"wallpaper": OLD})["wallpaper"] == "sparky"


def test_the_eye_board_accepts_the_old_persona():
    board = eye_mood.MoodBoard()
    board.set_persona(OLD)
    assert board.persona() == "sparky"


def test_brief_and_report_accept_the_old_persona():
    assert brief.build_brief(persona=OLD) == brief.build_brief(persona="sparky")
    assert notify.format_report([], persona=OLD).startswith("Sparky")


def test_cli_persona_and_backdrop_arguments_accept_the_old_name():
    parser = build_parser()
    assert parser.parse_args(["brief", "--persona", OLD]).persona == "sparky"
    assert parser.parse_args(["repl", "--backdrop", OLD]).backdrop == "sparky"


def test_documents_saved_under_the_old_name_stay_visible_to_sparky(tmp_path: Path):
    with Knowledge(tmp_path / "knowledge.db") as kb:
        kb.add_document("a", "topic", "lantern oil notes", persona_scope=OLD)
        assert kb.get_document("a")["persona_scope"] == "sparky"
        kb.conn.execute("UPDATE memory_docs SET persona_scope = ? WHERE doc_id = 'a'", (OLD,))
        found = kb.search_documents("lantern", persona=OLD)
        assert [row["doc_id"] for row in found] == ["a"]


def test_a_roster_naming_the_old_persona_loads_as_sparky():
    task = {"id": "t", "trigger": "on demand", "done_when": "done"}
    agent = agents_mod._parse_agent("x", {"kind": "model", "mandate": "m", "reports_to": "owner", "tasks": [task], "persona_scope": ["nebula", OLD]}, {})
    assert agent.persona_scope == ("nebula", "sparky")


def test_a_personas_section_saved_under_the_old_name_is_read_as_sparky(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"personas": {OLD: {"display_name": "Kept"}}}), encoding="utf-8")
    cfg = config_mod.load(path)
    assert cfg["personas"] == {"sparky": {"display_name": "Kept"}}

