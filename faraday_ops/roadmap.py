"""G7 — Kanban Roadmap: cards, columns, and hand-off to agent jobs."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


COLUMNS = ("backlog", "in_progress", "review", "done")


def _roadmap_path(project: Path) -> Path:
    """Return the path to the roadmap JSON file."""
    brain_dir = project / ".faraday"
    brain_dir.mkdir(parents=True, exist_ok=True)
    return brain_dir / "roadmap.json"


def _load_roadmap(path: Path) -> dict:
    """Load roadmap data, returning empty structure if missing."""
    if not path.exists():
        return {"cards": []}
    return json.loads(path.read_text())


def _save_roadmap(path: Path, data: dict) -> None:
    """Atomically save roadmap data via tmp+rename."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def add_card(
    project: Path, *, title: str, detail: str = "", column: str = "backlog"
) -> dict[str, Any]:
    """Add a card to the roadmap in the given column."""
    if column not in COLUMNS:
        raise ValueError(f"invalid column: {column}")
    path = _roadmap_path(project)
    data = _load_roadmap(path)
    card = {
        "id": uuid.uuid4().hex[:8],
        "title": title,
        "detail": detail,
        "column": column,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    data["cards"].append(card)
    _save_roadmap(path, data)
    return card


def move_card(project: Path, card_id: str, column: str) -> dict[str, Any]:
    """Move a card to the given column."""
    if column not in COLUMNS:
        raise ValueError(f"invalid column: {column}")
    path = _roadmap_path(project)
    data = _load_roadmap(path)
    for card in data["cards"]:
        if card["id"] == card_id:
            card["column"] = column
            _save_roadmap(path, data)
            return card
    raise ValueError(f"card not found: {card_id}")


def list_cards(project: Path) -> list[dict[str, Any]]:
    """Return all cards in the roadmap."""
    path = _roadmap_path(project)
    data = _load_roadmap(path)
    return data["cards"]


def hand_card_to_agent(
    project: Path,
    card_id: str,
    *,
    cfg: dict[str, Any],
    schedule: str = "on_demand",
) -> dict[str, Any]:
    """Move a card to in_progress and create a job entry."""
    # Move card to in_progress
    moved = move_card(project, card_id, "in_progress")

    # Resolve data_dir from cfg
    data_dir: str | None = None
    if "paths" in cfg and isinstance(cfg["paths"], dict) and "data_dir" in cfg["paths"]:
        data_dir = cfg["paths"]["data_dir"]
    elif "data_dir" in cfg:
        data_dir = cfg["data_dir"]

    if data_dir is None:
        from . import config as config_mod

        data_dir = config_mod.data_dir(cfg)

    data_dir_path = Path(data_dir)
    data_dir_path.mkdir(parents=True, exist_ok=True)

    jobs_file = data_dir_path / "jobs.json"
    if jobs_file.exists():
        jobs_data = json.loads(jobs_file.read_text())
    else:
        jobs_data = []

    job = {
        "id": uuid.uuid4().hex[:8],
        "title": moved["title"],
        "prompt": moved.get("detail", ""),
        "schedule": schedule,
        "enabled": True,
        "roadmap_card_id": card_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    jobs_data.append(job)
    tmp = jobs_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs_data, indent=2))
    tmp.replace(jobs_file)

    return {"ok": True, "card": moved, "job": job}
