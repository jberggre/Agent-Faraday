"""Tests for faraday_ops.workbench.team_apply.TeamService."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

import pytest
import yaml

from faraday_ops.workbench.customization import (
    CustomizationService,
)
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.team_apply import TeamService

from tests.conftest import repo_config_file

# --------------------------------------------------------------------------- fixtures


def _copy_repo_to(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Copy config/agents.yaml, the repository config and skills/ into tmp_path.

    Returns (agents_yaml, config_yaml, skills_dir).
    """
    repo_root = Path(__file__).resolve().parent.parent  # tt root
    agents_src = repo_root / "config" / "agents.yaml"
    config_src = repo_config_file(repo_root)
    skills_src = repo_root / "skills"

    dest_agents = tmp_path / "config" / "agents.yaml"
    dest_config = tmp_path / "config" / "config.yaml"
    dest_skills = tmp_path / "skills"

    dest_agents.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(agents_src, dest_agents)
    shutil.copy2(config_src, dest_config)
    if skills_src.is_dir():
        shutil.copytree(skills_src, dest_skills)

    return dest_agents, dest_config, dest_skills


def _make_service(tmp_path: Path):
    """Build a CustomizationService and TeamService on copies in tmp_path."""
    agents_yaml, config_yaml, skills_dir = _copy_repo_to(tmp_path)
    cfg = yaml.safe_load(config_yaml.read_text(encoding="utf-8"))
    store = WorkbenchStore(tmp_path / "workbench.db")
    customization = CustomizationService(
        roster_path=agents_yaml,
        skills_dir=skills_dir,
        store=store,
        revisions_dir=tmp_path / "revisions",
    )
    service = TeamService(cfg, customization, config_path=config_yaml)
    return service, agents_yaml, config_yaml, skills_dir, cfg


# --------------------------------------------------------------------------- tests


def test_preview_of_model_change_leaves_both_files_untouched(tmp_path):
    """Preview does not write anything."""
    service, agents_yaml, config_yaml, _skills_dir, cfg = _make_service(tmp_path)

    before_agents = agents_yaml.read_bytes()
    before_config = config_yaml.read_bytes()

    body = {
        "changes": [
            {"op": "model", "position": "builder", "model": "qwen4:35b-a3b"},
        ]
    }
    result = service.preview(body)

    assert result["ok"] is True
    assert "preview_id" in result
    assert result["confirm"] == "APPLY TEAM"
    # Files must be untouched
    assert agents_yaml.read_bytes() == before_agents
    assert config_yaml.read_bytes() == before_config


def test_apply_with_wrong_phrase_raises_403_and_files_unchanged(tmp_path):
    """Wrong confirm → 403, no writes."""
    service, agents_yaml, config_yaml, _skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {"op": "model", "position": "builder", "model": "qwen4:35b-a3b"},
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    before_agents = agents_yaml.read_bytes()
    before_config = config_yaml.read_bytes()

    with pytest.raises(WorkbenchError) as exc:
        service.apply({"preview_id": pid, "confirm": "WRONG PHRASE"})
    assert exc.value.status == 403
    assert exc.value.code == "confirmation_mismatch"
    assert agents_yaml.read_bytes() == before_agents
    assert config_yaml.read_bytes() == before_config


def test_apply_hands_to_reorder_changes_one_line_and_restart_needed(tmp_path):
    """A hands_to reorder changes exactly one line of config.yaml."""
    service, agents_yaml, config_yaml, _skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {"op": "hands_to", "position": "builder", "helpers": ["copilot"]},
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    original_lines = config_yaml.read_text(encoding="utf-8").splitlines()
    changed_count_before = sum(1 for line in original_lines if "builder:" in line and "{" in line)

    result = service.apply({"preview_id": pid, "confirm": "APPLY TEAM"})

    assert result["ok"] is True
    assert result["applied"] is True
    assert result["restart_needed"] is True

    new_lines = config_yaml.read_text(encoding="utf-8").splitlines()
    changed_count_after = sum(1 for line in new_lines if "builder:" in line and "{" in line)
    # Exactly one line of the builder seat was modified
    assert changed_count_before == changed_count_after

    # Count actual diff lines
    diff_lines = [i for i, (a, b) in enumerate(zip(original_lines, new_lines)) if a != b]
    assert len(diff_lines) == 1


def test_apply_reports_to_change_increases_revisions_and_lint_passes(tmp_path):
    """A reports_to change makes revisions one entry longer and lint still passes."""
    service, agents_yaml, config_yaml, skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {"op": "reports_to", "position": "vision", "to": "owner"},
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    revisions_before = service.customization.revisions()["revisions"]
    assert len(revisions_before) == 0

    result = service.apply({"preview_id": pid, "confirm": "APPLY TEAM"})

    assert result["ok"] is True
    assert result["applied"] is True
    assert result["revision"] != ""

    revisions_after = service.customization.revisions()["revisions"]
    assert len(revisions_after) == 1
    assert revisions_after[0]["kind"] == "roster"
    assert revisions_after[0]["applied"] is True

    # Lint should still pass on the copies
    roster_data = service.customization.roster()
    assert roster_data["valid"] is True


def test_apply_add_position_creates_skill_stub_and_lint_passes(tmp_path):
    """An add_position creates skills/<id>/<skill>.md and lint passes."""
    service, agents_yaml, config_yaml, skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {
                "op": "add_position",
                "id": "analyst",
                "display_name": "Analyst",
                "mandate": "Do analysis.",
                "task_id": "analysis_task",
                "task_text": "Run analysis.",
                "reports_to": "owner",
                "model": "gemma4:12b",
            },
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    skill_dir = skills_dir / "analyst"
    assert not skill_dir.exists()

    result = service.apply({"preview_id": pid, "confirm": "APPLY TEAM"})

    assert result["ok"] is True
    assert result["applied"] is True

    # Skill stub should exist (task_id "analysis_task" → skill name "analysis-task")
    skill_file = skill_dir / "analysis-task.md"
    assert skill_file.exists()

    # Lint should pass on the copies
    roster_data = service.customization.roster()
    assert roster_data["valid"] is True


def test_apply_add_position_removes_stub_when_apply_roster_raises(tmp_path):
    """Gap 1: if apply_roster raises after stubs are written, stubs must be cleaned up."""
    service, agents_yaml, config_yaml, skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {
                "op": "add_position",
                "id": "analyst",
                "display_name": "Analyst",
                "mandate": "Do analysis.",
                "task_id": "analysis_task",
                "task_text": "Run analysis.",
                "reports_to": "owner",
                "model": "gemma4:12b",
            },
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    skill_dir = skills_dir / "analyst"
    assert not skill_dir.exists()

    # Record original file contents for comparison
    before_agents = agents_yaml.read_bytes()
    before_config = config_yaml.read_bytes()

    # Monkey-patch apply_roster to raise
    def failing_apply_roster(*args, **kwargs):
        raise RuntimeError("simulated failure")
    service.customization.apply_roster = failing_apply_roster

    with pytest.raises(RuntimeError, match="simulated failure"):
        service.apply({"preview_id": pid, "confirm": "APPLY TEAM"})

    # The stub file must be gone (check the specific file, not just the dir)
    skill_file = skill_dir / "analysis-task.md"
    assert not skill_file.exists(), f"stub {skill_file} still exists"
    # Also ensure the directory was cleaned up
    assert not skill_dir.exists(), f"stub dir {skill_dir} still exists"

    # Both yaml files must be unchanged
    assert agents_yaml.read_bytes() == before_agents
    assert config_yaml.read_bytes() == before_config


def test_apply_hands_to_preserves_config_mode(tmp_path):
    """Gap 2: writing config.yaml through mkstemp must preserve the original file mode."""
    service, agents_yaml, config_yaml, _skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {"op": "hands_to", "position": "builder", "helpers": ["copilot"]},
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    # Set the config file to a specific mode (0o644)
    os.chmod(config_yaml, 0o644)
    original_mode = stat.S_IMODE(os.stat(config_yaml).st_mode)
    assert original_mode == 0o644

    result = service.apply({"preview_id": pid, "confirm": "APPLY TEAM"})

    assert result["ok"] is True
    # Mode must still be 0o644 after the apply
    final_mode = stat.S_IMODE(os.stat(config_yaml).st_mode)
    assert final_mode == 0o644, f"Expected mode {oct(0o644)}, got {oct(final_mode)}"


def test_apply_after_hand_editing_raises_409(tmp_path):
    """If a file changed since preview, apply raises 409."""
    service, agents_yaml, config_yaml, _skills_dir, cfg = _make_service(tmp_path)

    body = {
        "changes": [
            {"op": "model", "position": "builder", "model": "qwen4:35b-a3b"},
        ]
    }
    preview_result = service.preview(body)
    pid = preview_result["preview_id"]

    # Hand-edit agents.yaml
    original_text = agents_yaml.read_text(encoding="utf-8")
    agents_yaml.write_text(original_text + "# hand edited\n", encoding="utf-8")

    with pytest.raises(WorkbenchError) as exc:
        service.apply({"preview_id": pid, "confirm": "APPLY TEAM"})
    assert exc.value.status == 409
    assert exc.value.code == "changed"

    # Restore for cleanliness
    agents_yaml.write_text(original_text, encoding="utf-8")


# --------------------------------------------------------------------------- hermetic check helpers

def _run_twice(tmp_path: Path):
    """Run all tests in this module twice to verify hermeticity."""
    import subprocess
    result1 = subprocess.run(
        ["python", "-m", "pytest", __file__, "-v", "--tb=short"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
    )
    assert result1.returncode == 0, f"First run failed:\n{result1.stdout}\n{result1.stderr}"

    result2 = subprocess.run(
        ["python", "-m", "pytest", __file__, "-v", "--tb=short"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
    )
    assert result2.returncode == 0, f"Second run failed:\n{result2.stdout}\n{result2.stderr}"


def test_preview_gives_a_new_position_the_chat_model_that_runs_its_model(tmp_path):
    """The service passes chat provider models, so a new position's seat gets a chat entry."""
    service, _agents, _config, _skills, cfg = _make_service(tmp_path)
    model = next(iter(cfg["seats"]["chat_providers"].values()))["model"]
    wanted = next(k for k, v in cfg["seats"]["chat_providers"].items() if v["model"] == model)
    body = {"changes": [{"op": "add_position", "id": "scout", "name": "Scout", "reports_to": "owner",
                         "model": model, "mandate": "Find things.", "task_id": "find_things",
                         "task_text": "find a thing"}]}
    preview = service.preview(body)
    assert f'chat:{wanted}' in preview["config_diff"]


def test_the_team_service_builds_the_tree_with_the_images_node(tmp_path):
    service, _agents, _config, _skills, _cfg = _make_service(tmp_path)
    ids = [p["id"] for p in service._build_tree()["positions"]]
    assert "images" in ids
