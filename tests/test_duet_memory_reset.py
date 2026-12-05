"""D13: Memory reset requires explicit confirmation and removes only Faraday memory artifacts."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.memory_reset import CONFIRM_PHRASE, reset_memory


def test_reset_memory_requires_exact_confirmation_and_preserves_non_memory_files(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "memory_notes.json").write_text('["note"]', encoding="utf-8")
    (data_dir / "graph.db").write_text("db", encoding="utf-8")
    (data_dir / "brain").mkdir()
    (data_dir / "brain" / "BRAIN.md").write_text("# Brain", encoding="utf-8")
    # Non-memory file must NEVER be touched
    keep = data_dir / "faraday.db"
    keep.write_text("keep-me", encoding="utf-8")

    cfg = {"paths": {"data_dir": str(data_dir)}}

    # Wrong or empty confirmation phrase is refused and nothing is deleted
    for bad in ("", "yes", "reset memory", "RESET"):
        with pytest.raises(ValueError, match="RESET MEMORY"):
            reset_memory(cfg, confirm_phrase=bad)
    assert (data_dir / "memory_notes.json").exists()

    # Exact phrase clears memory artifacts and keeps non-memory files intact
    res = reset_memory(cfg, confirm_phrase=CONFIRM_PHRASE)
    assert res["ok"] is True
    assert not (data_dir / "memory_notes.json").exists()
    assert not (data_dir / "graph.db").exists()
    assert not (data_dir / "brain").exists()
    assert keep.exists() and keep.read_text(encoding="utf-8") == "keep-me"
