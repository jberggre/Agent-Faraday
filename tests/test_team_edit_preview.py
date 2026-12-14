"""Tests for faraday_ops.workbench.team_edit.preview."""

from __future__ import annotations

from tests.conftest import repo_config_file

from pathlib import Path

import difflib
import shutil

import yaml
import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _copy_real_files(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Copy the repo's real config/agents.yaml, config/config.yaml and skills/ into tmp_path.

    Returns (agents_path, config_path, skills_dir).
    """
    # The workspace root is the parent of faraday_ops/.
    workspace_root = Path(__file__).resolve().parent.parent

    agents_src = workspace_root / "config" / "agents.yaml"
    config_src = repo_config_file(workspace_root)
    skills_src = workspace_root / "skills"

    agents_dst = tmp_path / "agents.yaml"
    config_dst = tmp_path / "config.yaml"
    skills_dst = tmp_path / "skills"

    agents_dst.write_text(agents_src.read_text())
    config_dst.write_text(config_src.read_text())
    shutil.copytree(skills_src, skills_dst)

    return agents_dst, config_dst, skills_dst


def _build_tree(agents_path: Path, config_path: Path) -> dict:
    """Build the team tree from real files."""
    from faraday_ops.workbench.team_tree import build

    agents = yaml.safe_load(agents_path.read_text())["agents"]
    config = yaml.safe_load(config_path.read_text())
    seats_cfg = config.get("seats", {})
    helpers: list[dict] = []  # no helpers in the real files
    return build(agents, seats_cfg, helpers)


def _diff(old: str, new: str) -> str:
    """Return a unified diff string."""
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), lineterm=""))


# ---------------------------------------------------------------------------
# Test 1: model change
# ---------------------------------------------------------------------------

class TestModelChange:
    def test_model_change(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)

        draft = {"changes": [{"op": "model", "position": "builder", "model": "gemma4:12b"}]}

        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_path.read_text(),
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[],
            skills_dir=skills_dir,
        )

        # agents_text should have changed for builder's model line
        assert result["agents_diff"] != ""
        assert "gemma4:12b" in result["agents_diff"]
        # config_text should be unchanged
        assert result["config_diff"] == ""
        # restart_needed is False when only agents.yaml changed
        assert result["restart_needed"] is False
        # lint ok
        assert result["lint"]["ok"] is True
        # words should contain a sentence about the model change
        assert len(result["words"]) >= 1


# ---------------------------------------------------------------------------
# Test 2: hands_to reorder changes exactly one line of config_text
# ---------------------------------------------------------------------------

class TestHandsToReorder:
    def test_hands_to_reorder(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)
        config_text = config_path.read_text()

        draft = {
            "changes": [
                {"op": "hands_to", "position": "builder", "helpers": ["copilot", "opencode-zen"]},
            ]
        }

        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_text,
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[{"name": "copilot", "state": "available"}, {"name": "opencode-zen", "state": "available"}],
            skills_dir=skills_dir,
        )

        # config_text should have changed (one line)
        assert result["config_diff"] != ""
        # agents_text unchanged
        assert result["agents_diff"] == ""
        # restart_needed is True when config changes
        assert result["restart_needed"] is True
        # lint ok
        assert result["lint"]["ok"] is True


# ---------------------------------------------------------------------------
# Test 3: reports_to change with lint ok
# ---------------------------------------------------------------------------

class TestReportsToChange:
    def test_reports_to_change(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)

        draft = {
            "changes": [
                {"op": "reports_to", "position": "dispatcher", "to": "owner"},
            ]
        }

        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_path.read_text(),
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[],
            skills_dir=skills_dir,
        )

        # agents_text should have changed (escalation line)
        assert result["agents_diff"] != ""
        # config unchanged
        assert result["config_diff"] == ""
        # restart_needed is False
        assert result["restart_needed"] is False
        # lint ok
        assert result["lint"]["ok"] is True


# ---------------------------------------------------------------------------
# Test 4: add_position makes lint ok and returns one skill file
# ---------------------------------------------------------------------------

class TestAddPosition:
    def test_add_position(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)

        draft = {
            "changes": [
                {
                    "op": "add_position",
                    "id": "newagent",
                    "name": "New Agent",
                    "model": "gemma4:12b",
                    "mandate": "Do new things.",
                    "task_id": "do_new_thing",
                    "task_text": "Perform a new task.",
                    "reports_to": "owner",
                }
            ]
        }

        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_path.read_text(),
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[],
            skills_dir=skills_dir,
        )

        # agents_text should have changed
        assert result["agents_diff"] != ""
        # config changes because add_seat adds a new seat line
        assert result["config_diff"] != ""
        # restart_needed is True when config changes
        assert result["restart_needed"] is True
        # lint ok
        assert result["lint"]["ok"] is True
        # exactly one skill file returned
        assert len(result["skill_files"]) == 1
        skill = result["skill_files"][0]
        assert "path" in skill
        assert "text" in skill
        assert "skills/newagent/" in skill["path"]


# ---------------------------------------------------------------------------
# Bug 2 test: hands_to for a position with no seat line must add the seat
# ---------------------------------------------------------------------------

class TestHandsToNoSeatLine:
    """Bug 2: hands_to for embedder (no seat line) should call add_seat, not set_seat."""

    def test_hands_to_no_seat_line(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)
        config_text = config_path.read_text()

        # embedder has no line in the seats: block of config.yaml
        draft = {
            "changes": [
                {"op": "hands_to", "position": "embedder", "helpers": ["copilot"]},
            ]
        }

        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_text,
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[{"name": "copilot", "state": "available"}],
            skills_dir=skills_dir,
        )

        # Should not raise SeatsDraftError; should succeed and produce a config diff
        assert result["config_diff"] != ""
        assert "embedder" in result["config_diff"]


# ---------------------------------------------------------------------------
# Bug 3 test: chat_models parameter for new positions
# ---------------------------------------------------------------------------

class TestChatModelsForNewPosition:
    """Bug 3: add_position with model should get the right chat provider via chat_models."""

    def test_add_position_chat_model_match(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)

        draft = {
            "changes": [
                {
                    "op": "add_position",
                    "id": "newagent",
                    "name": "New Agent",
                    "model": "gemma4:12b",
                    "mandate": "Do new things.",
                    "task_id": "do_new_thing",
                    "task_text": "Perform a new task.",
                    "reports_to": "owner",
                }
            ]
        }

        # chat_models maps provider id -> model name
        chat_models = {"local-dispatcher": "gemma4:12b"}

        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_path.read_text(),
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[],
            skills_dir=skills_dir,
            chat_models=chat_models,
        )

        # The config diff should contain the new seat line with chat:local-dispatcher
        assert result["config_diff"] != ""
        assert "newagent" in result["config_diff"]
        assert "chat:local-dispatcher" in result["config_diff"]


# ---------------------------------------------------------------------------
# Test 5: add_position uses 'name' key (Bug 1)
# ---------------------------------------------------------------------------

class TestAddPositionNameKey:
    """Bug 1: add_position change must use 'name' key, not 'display_name'."""

    def test_add_position_uses_name_key(self, tmp_path: Path):
        from faraday_ops.workbench.team_edit import preview

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)

        # Use 'name' key (not 'display_name') — this is the correct shape
        draft = {
            "changes": [
                {
                    "op": "add_position",
                    "id": "newagent",
                    "name": "New Agent",
                    "model": "gemma4:12b",
                    "mandate": "Do new things.",
                    "task_id": "do_new_thing",
                    "task_text": "Perform a new task.",
                    "reports_to": "owner",
                }
            ]
        }

        # This should NOT raise KeyError: 'display_name'
        result = preview(
            draft,
            agents_text=agents_path.read_text(),
            config_text=config_path.read_text(),
            tree=tree,
            catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
            chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
            helpers=[],
            skills_dir=skills_dir,
        )

        # agents_text should have changed with the new position block
        assert result["agents_diff"] != ""
        assert "newagent" in result["agents_diff"]
        # The YAML block should use 'name' key (display_name is what gets written)
        assert "New Agent" in result["agents_text"]


# ---------------------------------------------------------------------------
# Block-style seats test (G1)
# ---------------------------------------------------------------------------

def _write_block_style_seats(config_path: Path) -> None:
    """Rewrite the inner ``seats:`` block to multi-line YAML.

    The real config has flow-style seat lines like::

        dispatcher: {chat: [...], delegate: [...]}

    This function rewrites them to block style so that the line-scan
    editor in seats_draft cannot find any matching ``_SEAT_LINE_RE``
    patterns, which triggers ``SeatsDraftError("no seats found to insert after")``.
    """
    import re as _re
    text = config_path.read_text(encoding="utf-8")
    lines = text.splitlines(True)
    new_lines: list[str] = []
    in_inner_seats_header = False

    for line in lines:
        stripped = line.rstrip("\n\r")

        # Detect the inner "  seats:" header (4-space indent).
        if not in_inner_seats_header and _re.match(r"^ {2}seats:\s*$", stripped):
            in_inner_seats_header = True
            new_lines.append(line)
            continue

        if in_inner_seats_header:
            m = _re.match(r"^ {4}(\w+):\s*\{(.*)\}\s*$", stripped)
            if m:
                seat_name = m.group(1)
                from faraday_ops.workbench.seats_draft import _parse_flow_map
                seat_data = _parse_flow_map(m.group(2))
                # Write as block-style YAML (multi-line) so the line-scan
                # editor in seats_draft cannot find a matching flow map.
                new_lines.append(f"    {seat_name}:\n")
                for k, v in seat_data.items():
                    if isinstance(v, list):
                        items = ", ".join(f'"{i}"' for i in v)
                        val_str = f"[{items}]"
                    elif isinstance(v, bool):
                        val_str = "true" if v else "false"
                    elif isinstance(v, str):
                        val_str = f'"{v}"'
                    else:
                        val_str = str(v)
                    new_lines.append(f"      {k}: {val_str}\n")
                continue
            elif stripped.strip() and not stripped.startswith(" "):
                in_inner_seats_header = False
                new_lines.append(line)
                continue
            else:
                # blank line or continuation — skip
                continue

        new_lines.append(line)

    config_path.write_text("".join(new_lines), encoding="utf-8")


class TestBlockStyleSeats:
    """G1: block-style seats must produce a clear TeamEditError."""

    def test_preview_block_style_seats_raises_team_edit_error(self, tmp_path: Path):
        """When seats are block-style, preview raises TeamEditError with 'one line per role'."""
        from faraday_ops.workbench.team_edit import preview, TeamEditError

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        tree = _build_tree(agents_path, config_path)

        # Rewrite the seats block to block style.
        _write_block_style_seats(config_path)

        draft = {
            "changes": [
                {
                    "op": "add_position",
                    "id": "scout",
                    "name": "Scout",
                    "mandate": "Find things.",
                    "task_id": "find_things",
                    "task_text": "find a thing",
                    "reports_to": "owner",
                    "model": "gemma4:12b",
                },
            ]
        }

        with pytest.raises(TeamEditError) as exc_info:
            preview(
                draft,
                agents_text=agents_path.read_text(),
                config_text=config_path.read_text(),
                tree=tree,
                catalogue=["gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b", "nomic-embed-text"],
                chat_providers=list(yaml.safe_load(config_path.read_text())["seats"]["chat_providers"].keys()),
                helpers=[],
                skills_dir=skills_dir,
            )

        msg = str(exc_info.value).lower()
        assert "one line per role" in msg or "one line" in msg, \
            f"Expected 'one line' hint in error message, got: {exc_info.value}"

    def test_preview_block_style_seats_via_service_raises_400(self, tmp_path: Path):
        """TeamService.preview turns the SeatsDraftError into a WorkbenchError 400."""
        from faraday_ops.workbench.team_apply import TeamService
        from faraday_ops.workbench.customization import CustomizationService
        from faraday_ops.workbench.errors import WorkbenchError
        from faraday_ops.workbench.store import WorkbenchStore

        agents_path, config_path, skills_dir = _copy_real_files(tmp_path)
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))

        # Rewrite the seats block to block style.
        _write_block_style_seats(config_path)

        store = WorkbenchStore(tmp_path / "workbench.db")
        customization = CustomizationService(
            roster_path=agents_path,
            skills_dir=skills_dir,
            store=store,
            revisions_dir=tmp_path / "revisions",
        )
        service = TeamService(cfg, customization, config_path=config_path)

        draft = {
            "changes": [
                {
                    "op": "add_position",
                    "id": "scout",
                    "name": "Scout",
                    "mandate": "Find things.",
                    "task_id": "find_things",
                    "task_text": "find a thing",
                    "reports_to": "owner",
                    "model": "gemma4:12b",
                },
            ]
        }

        with pytest.raises(WorkbenchError) as exc_info:
            service.preview(draft)

        err = exc_info.value
        assert err.status == 400
        msg = str(err).lower()
        assert "one line per role" in msg or "one line" in msg, \
            f"Expected 'one line' hint in error message, got: {err}"
        # Should also mention config.yaml or editing by hand
        assert "config.yaml" in msg or "edit" in msg, \
            f"Expected 'config.yaml' or 'edit' hint in error message, got: {err}"


# ---------------------------------------------------------------------------
# Image-order preview.
# ---------------------------------------------------------------------------

SAMPLE_CONFIG_WITH_IMAGES = """\
seats:
  chat_providers:
    local: {provider: ollama, model: gemma4:12b}
  seats:
    dispatcher: {chat: ["chat:local-dispatcher"], delegate: []}
images:
  order: []
  providers: {}
"""


class TestImageOrderPreview:
    """preview with image_order changes the config correctly."""

    def test_image_order_changes_one_line(self, tmp_path):
        """An image_order preview changes exactly one config line."""
        from faraday_ops.workbench.team_edit import preview

        draft = {"changes": [{"op": "image_order", "providers": ["flux", "sora"]}]}
        agents_text = "agents:\n  dispatcher: {model: gemma4:12b, escalation: owner}\n"
        config_text = SAMPLE_CONFIG_WITH_IMAGES

        result = preview(
            draft,
            agents_text=agents_text,
            config_text=config_text,
            tree={"root": "owner", "positions": [{"id": "dispatcher", "name": "Dispatcher", "model": "gemma4:12b", "reports_to": "owner", "reports": [], "chat": ["local-dispatcher"], "hands_to": [], "tasks": [], "vision": False}], "routes": {}, "helpers": []},
            catalogue=["gemma4:12b"],
            chat_providers=["local-dispatcher"],
            helpers=[],
            skills_dir=str(tmp_path),
            image_providers=["flux", "sora"],
        )

        # Exactly one line should differ in config_diff.
        diff_lines = result["config_diff"].splitlines()
        changed = [line for line in diff_lines if line.startswith("+") and not line.startswith("+++")]
        assert len(changed) == 1
        assert "flux" in changed[0]
        assert "sora" in changed[0]

    def test_image_order_words_empty_list(self, tmp_path):
        """An empty providers list says image generation is off."""
        from faraday_ops.workbench.team_edit import preview

        draft = {"changes": [{"op": "image_order", "providers": []}]}
        agents_text = "agents:\n  dispatcher: {model: gemma4:12b, escalation: owner}\n"
        config_text = SAMPLE_CONFIG_WITH_IMAGES

        result = preview(
            draft,
            agents_text=agents_text,
            config_text=config_text,
            tree={"root": "owner", "positions": [{"id": "dispatcher", "name": "Dispatcher", "model": "gemma4:12b", "reports_to": "owner", "reports": [], "chat": ["local-dispatcher"], "hands_to": [], "tasks": [], "vision": False}], "routes": {}, "helpers": []},
            catalogue=["gemma4:12b"],
            chat_providers=["local-dispatcher"],
            helpers=[],
            skills_dir=str(tmp_path),
            image_providers=["flux"],
        )

        assert any("image generation is off" in w.lower() for w in result["words"])

    def test_image_order_words_with_providers(self, tmp_path):
        """A non-empty providers list says images hands work to them."""
        from faraday_ops.workbench.team_edit import preview

        draft = {"changes": [{"op": "image_order", "providers": ["flux", "sora"]}]}
        agents_text = "agents:\n  dispatcher: {model: gemma4:12b, escalation: owner}\n"
        config_text = SAMPLE_CONFIG_WITH_IMAGES

        result = preview(
            draft,
            agents_text=agents_text,
            config_text=config_text,
            tree={"root": "owner", "positions": [{"id": "dispatcher", "name": "Dispatcher", "model": "gemma4:12b", "reports_to": "owner", "reports": [], "chat": ["local-dispatcher"], "hands_to": [], "tasks": [], "vision": False}], "routes": {}, "helpers": []},
            catalogue=["gemma4:12b"],
            chat_providers=["local-dispatcher"],
            helpers=[],
            skills_dir=str(tmp_path),
            image_providers=["flux", "sora"],
        )

        assert any("images hands work to" in w.lower() for w in result["words"])
