"""G6 (Project Brain markdown notes with history) and G7 (Kanban Roadmap -> hand to agent)."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.project_brain import (
    brain_map,
    build_agent_context,
    ensure_brain,
    note_history,
    read_note,
    write_note,
)
from faraday_ops.roadmap import (
    add_card,
    hand_card_to_agent,
    list_cards,
    move_card,
)


def test_g6_project_brain_notes_links_history_and_agent_context(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    brain_file = ensure_brain(proj)
    assert brain_file.is_file()

    write_note(proj, "BRAIN", "# Project Brain\nSee [[Architecture]] and [[ReleasePlan]].\n")
    write_note(proj, "Architecture", "# Architecture\nUses local Ollama.\n")
    write_note(proj, "Architecture", "# Architecture v2\nUses local Ollama + Tailscale.\n")

    note = read_note(proj, "BRAIN")
    assert set(note["links"]) == {"Architecture", "ReleasePlan"}

    hist = note_history(proj, "Architecture")
    assert len(hist) == 1
    assert "Uses local Ollama." in hist[0]["content"]

    gmap = brain_map(proj)
    assert "Architecture" in gmap["BRAIN"]

    ctx = build_agent_context(proj)
    assert "Project Brain" in ctx
    assert "Architecture v2" in ctx

    # Path traversal refused
    with pytest.raises(ValueError):
        read_note(proj, "../../etc/passwd")


def test_g7_kanban_roadmap_cards_and_hand_to_agent(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cfg = {"paths": {"data_dir": str(data_dir)}}

    card = add_card(proj, title="Automate weekly invoice check", detail="Run every Friday morning")
    assert card["column"] == "backlog"
    assert len(list_cards(proj)) == 1

    moved = move_card(proj, card["id"], "review")
    assert moved["column"] == "review"

    with pytest.raises(ValueError):
        move_card(proj, card["id"], "invalid_column")

    handed = hand_card_to_agent(proj, card["id"], cfg=cfg, schedule="weekly")
    assert handed["ok"] is True
    assert handed["card"]["column"] == "in_progress"
    assert handed["job"]["roadmap_card_id"] == card["id"]
    assert (data_dir / "jobs.json").is_file()
