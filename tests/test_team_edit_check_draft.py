"""Tests for check_draft in faraday_ops.workbench.team_edit."""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------------------
# Helpers to build a minimal tree.
# ---------------------------------------------------------------------------


def _make_tree(positions: list[dict]) -> dict:
    """Build a tree dict from position dicts (each with id, reports_to)."""
    pos_list = []
    for p in positions:
        pos_list.append({
            "id": p["id"],
            "name": p.get("name", p["id"]),
            "model": p.get("model", ""),
            "reports_to": p["reports_to"],
            "reports": [],
            "chat": [],
            "hands_to": [],
            "tasks": [],
            "vision": False,
        })
    # Wire reports lists.
    for pos in pos_list:
        esc = pos["reports_to"]
        if esc != "owner":
            for other in pos_list:
                if other["id"] == esc:
                    other["reports"].append(pos["id"])
    return {
        "root": "owner",
        "positions": pos_list,
        "routes": {},
        "helpers": [],
    }


def _make_helper(name: str, state: str = "ok") -> dict:
    return {"name": name, "state": state}


CATALOGUE = ["gemma4:12b", "qwen3.6:35b-a3b", "deepseek-r1:14b"]
CHAT_PROVIDERS = ["slack", "telegram", "signal"]
HELPERS = [
    _make_helper("printer"),
    _make_helper("archiver"),
    _make_helper("blocked_bot", "blocked"),
]

BASE_TREE = _make_tree([
    {"id": "dispatcher", "reports_to": "owner"},
    {"id": "architect", "reports_to": "owner"},
    {"id": "builder", "reports_to": "architect"},
])


def _draft(changes: list[dict]) -> dict:
    return {"changes": changes}


# ---------------------------------------------------------------------------
# Rule 1: moving a position under itself or under one of its own reports.
# ---------------------------------------------------------------------------


class TestRule1SelfUnder:
    """Moving a position under itself or under one of its own descendants."""

    def test_move_under_self_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = _make_tree([
            {"id": "a", "reports_to": "owner"},
        ])
        with pytest.raises(TeamEditError, match="would put it under itself"):
            check_draft(_draft([{"op": "reports_to", "position": "a", "to": "a"}]),
                        tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_move_under_descendant_raises(self):
        """builder reports to architect; try to make architect report to builder."""
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="would put it under itself"):
            check_draft(_draft([{"op": "reports_to", "position": "architect", "to": "builder"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_deep_cycle_raises(self):
        """a→b; make b report to a and a report to b — cycle."""
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = _make_tree([
            {"id": "a", "reports_to": "owner"},
            {"id": "b", "reports_to": "a"},
        ])
        with pytest.raises(TeamEditError, match="would put it under itself"):
            check_draft(_draft([
                {"op": "reports_to", "position": "a", "to": "b"},
                {"op": "reports_to", "position": "b", "to": "a"},
            ]),
                        tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_valid_move_under_owner_succeeds(self):
        """builder currently reports to architect; move it under owner — ok."""
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([{"op": "reports_to", "position": "builder", "to": "owner"}]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 1
        assert result[0]["to"] == "owner"


# ---------------------------------------------------------------------------
# Rule 2: new id must match pattern and not collide.
# ---------------------------------------------------------------------------


class TestRule2NewId:
    """Validation of add_position id."""

    def test_valid_new_id_succeeds(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([{"op": "add_position", "id": "new_one", "name": "New One", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""}]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 1

    def test_invalid_id_leading_digit(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="invalid position id"):
            check_draft(_draft([{"op": "add_position", "id": "1bad", "name": "X", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_invalid_id_uppercase(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="invalid position id"):
            check_draft(_draft([{"op": "add_position", "id": "BadId", "name": "X", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_existing_id_collides(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="already exists"):
            check_draft(_draft([{"op": "add_position", "id": "dispatcher", "name": "Dup", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_duplicate_new_id_in_draft(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="duplicate new position id"):
            check_draft(_draft([
                {"op": "add_position", "id": "new_one", "name": "X", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""},
                {"op": "add_position", "id": "new_one", "name": "Y", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""},
            ]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_id_too_long(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        long_id = "a" + "b" * 31  # 32 chars total — exceeds {1,30} after first char
        with pytest.raises(TeamEditError, match="invalid position id"):
            check_draft(_draft([{"op": "add_position", "id": long_id, "name": "X", "reports_to": "owner", "model": "", "mandate": "", "task_id": "", "task_text": ""}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)


# ---------------------------------------------------------------------------
# Rule 3: owner cannot be modified.
# ---------------------------------------------------------------------------


class TestRule3OwnerProtected:
    """The 'owner' position is immutable."""

    def test_model_on_owner_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="cannot modify the owner"):
            check_draft(_draft([{"op": "model", "position": "owner", "model": "gemma4:12b"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_reports_to_on_owner_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="cannot modify the owner"):
            check_draft(_draft([{"op": "reports_to", "position": "owner", "to": "architect"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_chat_on_owner_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="cannot modify the owner"):
            check_draft(_draft([{"op": "chat", "position": "owner", "chat": ["slack"]}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_hands_to_on_owner_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="cannot modify the owner"):
            check_draft(_draft([{"op": "hands_to", "position": "owner", "helpers": ["printer"]}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)


# ---------------------------------------------------------------------------
# Rule 4: dedup — same op+position keeps last; order by first appearance.
# ---------------------------------------------------------------------------


class TestRule4Dedup:
    """Two changes with the same op and position keep only the last."""

    def test_dedup_model_keeps_last(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([
            {"op": "model", "position": "dispatcher", "model": "gemma4:12b"},
            {"op": "model", "position": "dispatcher", "model": "qwen3.6:35b-a3b"},
        ]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 1
        assert result[0]["model"] == "qwen3.6:35b-a3b"

    def test_dedup_preserves_first_appearance_order(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([
            {"op": "model", "position": "dispatcher", "model": "gemma4:12b"},
            {"op": "chat", "position": "architect", "chat": ["slack"]},
            {"op": "model", "position": "dispatcher", "model": "qwen3.6:35b-a3b"},
        ]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        # dispatcher model should be first (first appearance order).
        assert result[0]["position"] == "dispatcher"
        assert result[1]["position"] == "architect"

    def test_different_ops_same_position_not_deduped(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([
            {"op": "model", "position": "dispatcher", "model": "gemma4:12b"},
            {"op": "chat", "position": "dispatcher", "chat": ["slack"]},
        ]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# Rule 5: empty changes list raises.
# ---------------------------------------------------------------------------


class TestRule5EmptyChanges:
    """An empty changes list raises 'nothing changed'."""

    def test_empty_list_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="nothing changed"):
            check_draft(_draft([]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_missing_changes_key_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="nothing changed"):
            check_draft({},
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)


# ---------------------------------------------------------------------------
# Rule 6: unknown position, unknown op, bad model, unknown/blocked helper.
# ---------------------------------------------------------------------------


class TestRule6BadValues:
    """Each bad value raises with a sentence naming it."""

    def test_unknown_position(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="unknown position 'ghost'"):
            check_draft(_draft([{"op": "model", "position": "ghost", "model": "gemma4:12b"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_unknown_op(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="unknown op 'banish'"):
            check_draft(_draft([{"op": "banish", "position": "dispatcher"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_model_not_in_catalogue(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="not in catalogue"):
            check_draft(_draft([{"op": "model", "position": "dispatcher", "model": "nonexistent"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_unknown_chat_provider(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="unknown chat provider"):
            check_draft(_draft([{"op": "chat", "position": "dispatcher", "chat": ["nonexistent"]}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_unknown_helper(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="unknown helper"):
            check_draft(_draft([{"op": "hands_to", "position": "dispatcher", "helpers": ["nonexistent"]}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_blocked_helper(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="blocked"):
            check_draft(_draft([{"op": "hands_to", "position": "dispatcher", "helpers": ["blocked_bot"]}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_empty_helpers_list_allowed(self):
        """An empty hands_to list is valid."""
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([{"op": "hands_to", "position": "dispatcher", "helpers": []}]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 1
        assert result[0]["helpers"] == []

    def test_duplicate_helpers_in_same_change(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="duplicate helpers"):
            check_draft(_draft([{"op": "hands_to", "position": "dispatcher", "helpers": ["printer", "printer"]}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_reports_to_unknown_position(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="unknown position"):
            check_draft(_draft([{"op": "reports_to", "position": "dispatcher", "to": "ghost"}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_reports_to_owner_allowed(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([{"op": "reports_to", "position": "builder", "to": "owner"}]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 1

    def test_add_position_unknown_parent(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="unknown position"):
            check_draft(_draft([{"op": "add_position", "id": "new_one", "name": "X", "reports_to": "ghost", "model": "", "mandate": "", "task_id": "", "task_text": ""}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)

    def test_add_position_bad_model(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        with pytest.raises(TeamEditError, match="not in catalogue"):
            check_draft(_draft([{"op": "add_position", "id": "new_one", "name": "X", "reports_to": "owner", "model": "nonexistent", "mandate": "", "task_id": "", "task_text": ""}]),
                        tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)


# ---------------------------------------------------------------------------
# Happy path: valid draft returns cleaned list.
# ---------------------------------------------------------------------------


class TestHappyPath:
    """A fully valid draft passes through."""

    def test_valid_draft_returns_changes(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([
            {"op": "model", "position": "dispatcher", "model": "qwen3.6:35b-a3b"},
            {"op": "chat", "position": "architect", "chat": ["slack", "telegram"]},
            {"op": "hands_to", "position": "builder", "helpers": ["printer", "archiver"]},
            {"op": "reports_to", "position": "dispatcher", "to": "owner"},
        ]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 4

    def test_add_position_succeeds(self):
        from faraday_ops.workbench.team_edit import check_draft

        result = check_draft(_draft([
            {"op": "add_position", "id": "reviewer", "name": "Reviewer", "reports_to": "architect", "model": "gemma4:12b", "mandate": "Review PRs", "task_id": "", "task_text": ""},
        ]),
                             tree=BASE_TREE, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS)
        assert len(result) == 1
        assert result[0]["id"] == "reviewer"


# ---------------------------------------------------------------------------
# Image-order validation and images-position immutability.
# ---------------------------------------------------------------------------


class TestImageOrderValidation:
    """check_draft validates image_order changes."""

    def test_valid_image_order_succeeds(self):
        from faraday_ops.workbench.team_edit import check_draft

        tree = _make_tree([{"id": "dispatcher", "reports_to": "owner"}])
        result = check_draft(
            _draft([{"op": "image_order", "providers": ["flux", "sora"]}]),
            tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
            image_providers=["flux", "sora"],
        )
        assert len(result) == 1
        assert result[0]["op"] == "image_order"
        assert result[0]["providers"] == ["flux", "sora"]

    def test_empty_image_order_succeeds(self):
        """An empty providers list is valid (turns image generation off)."""
        from faraday_ops.workbench.team_edit import check_draft

        tree = _make_tree([{"id": "dispatcher", "reports_to": "owner"}])
        result = check_draft(
            _draft([{"op": "image_order", "providers": []}]),
            tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
            image_providers=["flux"],
        )
        assert len(result) == 1

    def test_unknown_provider_refused(self):
        """An unknown provider id is refused with a plain sentence."""
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = _make_tree([{"id": "dispatcher", "reports_to": "owner"}])
        with pytest.raises(TeamEditError) as exc_info:
            check_draft(
                _draft([{"op": "image_order", "providers": ["flux", "unknown_provider"]}]),
                tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
                image_providers=["flux"],
            )
        assert "unknown image provider" in str(exc_info.value).lower()

    def test_duplicate_provider_refused(self):
        """Duplicate providers within the same change are refused."""
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = _make_tree([{"id": "dispatcher", "reports_to": "owner"}])
        with pytest.raises(TeamEditError) as exc_info:
            check_draft(
                _draft([{"op": "image_order", "providers": ["flux", "flux"]}]),
                tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
                image_providers=["flux"],
            )
        assert "duplicate" in str(exc_info.value).lower()

    def test_no_image_providers_allows_any(self):
        """When image_providers is not passed, any provider id is accepted."""
        from faraday_ops.workbench.team_edit import check_draft

        tree = _make_tree([{"id": "dispatcher", "reports_to": "owner"}])
        result = check_draft(
            _draft([{"op": "image_order", "providers": ["any_provider"]}]),
            tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
        )
        assert len(result) == 1


class TestImagesPositionImmutable:
    """The 'images' position cannot be given a model, moved, or removed."""

    def _make_tree_with_images(self):
        tree = _make_tree([{"id": "dispatcher", "reports_to": "owner"}])
        tree["positions"].append({
            "id": "images",
            "name": "Images",
            "model": "",
            "reports_to": "dispatcher",
            "reports": [],
            "chat": [],
            "hands_to": ["flux"],
            "tasks": [],
            "vision": False,
        })
        return tree

    def test_model_on_images_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = self._make_tree_with_images()
        with pytest.raises(TeamEditError) as exc_info:
            check_draft(
                _draft([{"op": "model", "position": "images", "model": "flux"}]),
                tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
            )
        assert "cannot modify the images position" in str(exc_info.value)

    def test_reports_to_on_images_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = self._make_tree_with_images()
        with pytest.raises(TeamEditError) as exc_info:
            check_draft(
                _draft([{"op": "reports_to", "position": "images", "to": "owner"}]),
                tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
            )
        assert "cannot modify the images position" in str(exc_info.value)

    def test_chat_on_images_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = self._make_tree_with_images()
        with pytest.raises(TeamEditError) as exc_info:
            check_draft(
                _draft([{"op": "chat", "position": "images", "chat": ["slack"]}]),
                tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
            )
        assert "cannot modify the images position" in str(exc_info.value)

    def test_hands_to_on_images_raises(self):
        from faraday_ops.workbench.team_edit import TeamEditError, check_draft

        tree = self._make_tree_with_images()
        with pytest.raises(TeamEditError) as exc_info:
            check_draft(
                _draft([{"op": "hands_to", "position": "images", "helpers": ["printer"]}]),
                tree=tree, catalogue=CATALOGUE, chat_providers=CHAT_PROVIDERS, helpers=HELPERS,
            )
        assert "cannot modify the images position" in str(exc_info.value)
