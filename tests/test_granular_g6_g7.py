"""G7 (Kanban Roadmap -> hand to agent)."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.roadmap import (
    add_card,
    hand_card_to_agent,
    list_cards,
    move_card,
)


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