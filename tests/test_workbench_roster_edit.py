from __future__ import annotations

import shutil

from faraday_ops import agents
from faraday_ops.workbench.customization import CustomizationService


def test_a_model_change_is_previewed_as_a_diff_then_applied(tmp_path):
    roster_path = tmp_path / "agents.yaml"
    shutil.copy(agents.DEFAULT_ROSTER, roster_path)
    service = CustomizationService(
        roster_path=roster_path,
        skills_dir=agents.SKILLS_DIR,
        revisions_dir=tmp_path / "revisions",
    )

    current = service.roster()
    assert current["ok"] is True
    draft = current["raw"].replace('model: "gemma4:12b"', 'model: "qwen3:8b"', 1)
    assert draft != current["raw"]

    preview = service.preview_roster({"draft": draft})
    assert "agents" in preview["changes"]["changed"]
    assert "qwen3:8b" in preview["diff"]
    assert preview["preview_id"]

    result = service.apply_roster(
        {"preview_id": preview["preview_id"], "confirm": preview["confirm"]}
    )
    assert result["ok"] is True
    written = roster_path.read_text(encoding="utf-8")
    assert 'model: "qwen3:8b"' in written
    assert "# The agent roster as a closed contract." in written
