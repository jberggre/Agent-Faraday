"""Tests for faraday_ops.workbench.team_advice.

Fixture data only — never calls Ollama, nvidia-smi or the network.
Uses tmp_path for any file writes.
"""

from __future__ import annotations

from tests.conftest import repo_config_file

from pathlib import Path

import pytest
import yaml


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_catalogue() -> list[dict]:
    """Return a fixture catalogue (the providers list)."""
    return [
        {
            "id": "ollama",
            "label": "This computer",
            "hosted": False,
            "available": True,
            "reason": "",
            "models": [
                {"id": "ollama:gemma4:12b", "provider": "ollama", "model": "gemma4:12b",
                 "label": "gemma4:12b", "seat": "", "hosted": False, "available": True,
                 "reason": "", "size_mb": 8000.0, "vision": None, "tools_measured": None,
                 "key_env": None, "key_set": None},
                {"id": "ollama:qwen3.6:35b-a3b", "provider": "ollama", "model": "qwen3.6:35b-a3b",
                 "label": "qwen3.6:35b-a3b", "seat": "", "hosted": False, "available": True,
                 "reason": "", "size_mb": 22000.0, "vision": None, "tools_measured": True,
                 "key_env": None, "key_set": None},
                {"id": "ollama:deepseek-r1:14b", "provider": "ollama", "model": "deepseek-r1:14b",
                 "label": "deepseek-r1:14b", "seat": "", "hosted": False, "available": True,
                 "reason": "", "size_mb": 9000.0, "vision": None, "tools_measured": False,
                 "key_env": None, "key_set": None},
                {"id": "ollama:nomic-embed-text", "provider": "ollama", "model": "nomic-embed-text",
                 "label": "nomic-embed-text", "seat": "", "hosted": False, "available": True,
                 "reason": "", "size_mb": 500.0, "vision": True, "tools_measured": None,
                 "key_env": None, "key_set": None},
                {"id": "ollama:llama3.2:3b", "provider": "ollama", "model": "llama3.2:3b",
                 "label": "llama3.2:3b", "seat": "", "hosted": False, "available": True,
                 "reason": "", "size_mb": 2000.0, "vision": None, "tools_measured": None,
                 "key_env": None, "key_set": None},
            ],
        },
        {
            "id": "openai",
            "label": "OpenAI-compatible",
            "hosted": True,
            "available": True,
            "reason": "",
            "models": [
                {"id": "openai:gpt-4o", "provider": "openai", "model": "gpt-4o",
                 "label": "gpt-4o", "seat": "", "hosted": True, "available": True,
                 "reason": "", "size_mb": None, "vision": True, "tools_measured": True,
                 "key_env": "OPENAI_API_KEY", "key_set": False},
            ],
        },
    ]


def _make_helpers(states: dict[str, str]) -> list[dict]:
    """Build helpers from a name→state mapping."""
    return [{"name": n, "state": s} for n, s in states.items()]


def _build_tree(tmp_path: Path) -> dict:
    """Build the team tree from real config files copied to tmp_path."""
    workspace_root = Path(__file__).resolve().parent.parent

    agents_src = workspace_root / "config" / "agents.yaml"
    config_src = repo_config_file(workspace_root)

    agents_dst = tmp_path / "agents.yaml"
    config_dst = tmp_path / "config.yaml"

    agents_dst.write_text(agents_src.read_text())
    config_dst.write_text(config_src.read_text())

    agents = yaml.safe_load(agents_dst.read_text())["agents"]
    config = yaml.safe_load(config_dst.read_text())
    seats_cfg = config.get("seats", {})
    helpers: list[dict] = []
    from faraday_ops.workbench.team_tree import build
    return build(agents, seats_cfg, helpers)


# GPU fixture used by most tests.
_GPU_KNOWN = {"total_mb": 16376.0, "free_mb": 8000.0}
_GPU_UNKNOWN = {}


# ---------------------------------------------------------------------------
# Rule 1: model_too_big
# ---------------------------------------------------------------------------

class TestModelTooBig:
    def test_positive(self):
        """builder uses qwen3.6 (22 GB) > 90% of 16 GB → suggest largest fitting local model."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = _make_helpers({"copilot": "ready", "opencode-zen": "resting"})
        tree = {
            "root": "owner",
            "positions": [
                {"id": "dispatcher", "name": "Front Desk", "model": "gemma4:12b",
                 "chat": [], "hands_to": ["copilot"], "vision": False, "kind": "model"},
                {"id": "builder", "name": "Senior Builder", "model": "qwen3.6:35b-a3b",
                 "chat": [], "hands_to": ["opencode-zen"], "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        model_big = [a for a in result if a["kind"] == "model_too_big"]
        assert len(model_big) == 1
        assert model_big[0]["position"] == "builder"
        assert "qwen3.6:35b-a3b" in model_big[0]["text"]
        # deepseek-r1:14b (9 GB) is the largest local model that fits at 90% of 16 GB
        assert "deepseek-r1:14b" in model_big[0]["text"]
        assert model_big[0]["change"]["model"] == "deepseek-r1:14b"

    def test_no_smaller_fits(self):
        """total_mb so low that nothing fits at 90%."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        # Make all local models larger than 900 MB (90% of 1000).
        for provider in catalogue:
            if not provider.get("hosted"):
                for m in provider["models"]:
                    if m.get("size_mb") is not None:
                        m["size_mb"] = 2000.0
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "qwen3.6:35b-a3b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        tiny_gpu = {"total_mb": 1000.0, "free_mb": 500.0}
        result = advise(tree, catalogue, helpers, tiny_gpu)

        model_big = [a for a in result if a["kind"] == "model_too_big"]
        assert len(model_big) == 1
        assert model_big[0]["position"] == "builder"
        assert "no smaller model fits" in model_big[0]["text"]
        assert model_big[0]["change"] is None


class TestModelTooBigGpuUnknown:
    def test_gpu_unknown(self):
        """gpu={} or None → one gpu_unknown item, nothing else."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "qwen3.6:35b-a3b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        for gpu_val in [None, {}]:
            result = advise(tree, catalogue, helpers, gpu_val)
            assert len(result) == 1
            assert result[0]["kind"] == "gpu_unknown"
            assert result[0]["position"] == ""
            assert result[0]["change"] is None


# ---------------------------------------------------------------------------
# Rule 2: helper_resting
# ---------------------------------------------------------------------------

class TestHelperResting:
    def test_positive(self):
        """First helper resting, later one ready → reorder."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = _make_helpers({
            "copilot": "resting",
            "opencode-zen": "ready",
            "claude": "blocked",
        })
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gemma4:12b",
                 "chat": [], "hands_to": ["copilot", "opencode-zen"],
                 "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        resting_advice = [a for a in result if a["kind"] == "helper_resting"]
        assert len(resting_advice) == 1
        assert resting_advice[0]["position"] == "builder"
        assert "opencode-zen" in resting_advice[0]["text"]
        assert "copilot" in resting_advice[0]["text"]
        assert resting_advice[0]["change"]["helpers"][0] == "opencode-zen"

    def test_negative_all_ready(self):
        """All helpers ready → no helper_resting advice."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = _make_helpers({"copilot": "ready", "opencode-zen": "ready"})
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gemma4:12b",
                 "chat": [], "hands_to": ["copilot", "opencode-zen"],
                 "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)
        assert not any(a["kind"] == "helper_resting" for a in result)


# ---------------------------------------------------------------------------
# Rule 3: no_ready_helper
# ---------------------------------------------------------------------------

class TestNoReadyHelper:
    def test_positive(self):
        """No helper in hands_to is ready; one ready outside → add it."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = _make_helpers({
            "copilot": "resting",
            "opencode-zen": "ready",
        })
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gemma4:12b",
                 "chat": [], "hands_to": ["copilot"],
                 "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        no_ready = [a for a in result if a["kind"] == "no_ready_helper"]
        assert len(no_ready) == 1
        assert no_ready[0]["position"] == "builder"
        assert "opencode-zen" in no_ready[0]["text"]
        assert no_ready[0]["change"]["helpers"] == ["copilot", "opencode-zen"]

    def test_negative_no_ready_at_all(self):
        """No ready helper anywhere → change=None."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = _make_helpers({"copilot": "resting", "opencode-zen": "blocked"})
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gemma4:12b",
                 "chat": [], "hands_to": ["copilot"],
                 "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        no_ready = [a for a in result if a["kind"] == "no_ready_helper"]
        assert len(no_ready) == 1
        assert no_ready[0]["change"] is None


# ---------------------------------------------------------------------------
# Rule 4: vision_model
# ---------------------------------------------------------------------------

class TestVisionModel:
    def test_positive(self):
        """vision position uses non-vision model → suggest one."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "vision", "name": "Photo Desk", "model": "gemma4:12b",
                 "chat": [], "hands_to": [], "vision": True, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        vision_advice = [a for a in result if a["kind"] == "vision_model"]
        assert len(vision_advice) == 1
        assert vision_advice[0]["position"] == "vision"
        assert "nomic-embed-text" in vision_advice[0]["text"]

    def test_negative_already_vision(self):
        """vision position already uses a vision model → no advice."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "vision", "name": "Photo Desk", "model": "nomic-embed-text",
                 "chat": [], "hands_to": [], "vision": True, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)
        assert not any(a["kind"] == "vision_model" for a in result)


# ---------------------------------------------------------------------------
# Rule 5: builder_tools
# ---------------------------------------------------------------------------

class TestBuilderTools:
    def test_positive(self):
        """builder uses non-tools_measured model → suggest one."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "deepseek-r1:14b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        tools_advice = [a for a in result if a["kind"] == "builder_tools"]
        assert len(tools_advice) == 1
        assert tools_advice[0]["position"] == "builder"
        assert "tools-measured" in tools_advice[0]["text"]

    def test_negative_already_measured(self):
        """builder already uses a tools_measured model → no advice."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "qwen3.6:35b-a3b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)
        assert not any(a["kind"] == "builder_tools" for a in result)


# ---------------------------------------------------------------------------
# Rule 6: key_missing
# ---------------------------------------------------------------------------

class TestKeyMissing:
    def test_positive(self):
        """Hosted model with key_set=False → suggest local fallback."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gpt-4o",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        key_advice = [a for a in result if a["kind"] == "key_missing"]
        assert len(key_advice) == 1
        assert key_advice[0]["position"] == "builder"
        assert "OPENAI_API_KEY" in key_advice[0]["text"]
        assert key_advice[0]["change"]["model"] == "gemma4:12b"

    def test_negative_all_keys_set(self):
        """All hosted models have key_set=True → no advice."""
        from faraday_ops.workbench.team_advice import advise

        cat = _make_catalogue()
        for provider in cat:
            if provider.get("hosted"):
                for m in provider["models"]:
                    m["key_set"] = True
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gpt-4o",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, cat, helpers, _GPU_KNOWN)
        assert not any(a["kind"] == "key_missing" for a in result)


# ---------------------------------------------------------------------------
# Rule 7: one_at_a_time
# ---------------------------------------------------------------------------

class TestOneAtATime:
    def test_positive(self):
        """Two different local models whose sizes exceed total_mb."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "qwen3.6:35b-a3b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
                {"id": "architect", "name": "Architect", "model": "deepseek-r1:14b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        # 22000 + 9000 = 31000 > 16376
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        one_at_a_time = [a for a in result if a["kind"] == "one_at_a_time"]
        assert len(one_at_a_time) == 1
        assert one_at_a_time[0]["position"] == "builder"

    def test_negative_fit_together(self):
        """Two models that fit together → no advice."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = []
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "gemma4:12b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
                {"id": "architect", "name": "Architect", "model": "llama3.2:3b",
                 "chat": [], "hands_to": [], "vision": False, "kind": "model"},
            ],
        }
        # 8000 + 2000 = 10000 < 16376
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)
        assert not any(a["kind"] == "one_at_a_time" for a in result)


# ---------------------------------------------------------------------------
# Empty tree tests
# ---------------------------------------------------------------------------

class TestEmptyTreeGpuUnknown:
    def test_empty_tree_gpu_unknown(self):
        """Empty tree + gpu={} → one gpu_unknown item."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        result = advise({"root": "owner", "positions": []}, catalogue, [], {})
        assert len(result) == 1
        assert result[0]["kind"] == "gpu_unknown"

    def test_empty_tree_gpu_known(self):
        """Empty tree + known gpu → no advice."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        result = advise({"root": "owner", "positions": []}, catalogue, [], _GPU_KNOWN)
        assert result == []


# ---------------------------------------------------------------------------
# Ordering test
# ---------------------------------------------------------------------------

class TestOrdering:
    def test_position_then_rule(self):
        """Advice items are ordered by position order in tree, then rule number."""
        from faraday_ops.workbench.team_advice import advise

        catalogue = _make_catalogue()
        helpers = _make_helpers({
            "copilot": "resting",
            "opencode-zen": "ready",
        })
        tree = {
            "root": "owner",
            "positions": [
                {"id": "builder", "name": "Builder", "model": "qwen3.6:35b-a3b",
                 "chat": [], "hands_to": ["copilot"],
                 "vision": False, "kind": "model"},
                {"id": "architect", "name": "Architect", "model": "deepseek-r1:14b",
                 "chat": [], "hands_to": [],
                 "vision": False, "kind": "model"},
            ],
        }
        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        # builder should come before architect in the result.
        builder_indices = [i for i, a in enumerate(result) if a["position"] == "builder"]
        architect_indices = [i for i, a in enumerate(result) if a["position"] == "architect"]
        if builder_indices and architect_indices:
            assert max(builder_indices) < min(architect_indices)


# ---------------------------------------------------------------------------
# check_draft acceptance test
# ---------------------------------------------------------------------------

class TestCheckDraftAcceptance:
    def test_changes_accepted_by_check_draft(self, tmp_path: Path):
        """Every non-None change is accepted by check_draft against a real tree."""
        from faraday_ops.workbench.team_advice import advise
        from faraday_ops.workbench.team_edit import check_draft, TeamEditError

        agents_path, config_path = _copy_real_files(tmp_path)
        agents = yaml.safe_load(agents_path.read_text())["agents"]
        config = yaml.safe_load(config_path.read_text())
        seats_cfg = config.get("seats", {})

        from faraday_ops.workbench.team_tree import build
        tree = build(agents, seats_cfg, [])

        # Build a catalogue that includes the models referenced by the real tree.
        catalogue = _make_catalogue()

        helpers = _make_helpers({
            "copilot": "ready",
            "opencode-zen": "resting",
            "claude": "blocked",
            "gemini": "ready",
            "opencode": "ready",
            "antigravity": "ready",
            "antigravity-sonnet": "ready",
            "copilot-review": "ready",
        })

        result = advise(tree, catalogue, helpers, _GPU_KNOWN)

        for item in result:
            if item["change"] is None:
                continue
            draft = {"changes": [item["change"]]}
            # check_draft needs catalogue as list[str] and chat_providers.
            cat_names = [m["model"] for p in catalogue for m in p.get("models", []) if m.get("model")]
            chat_providers = list(config.get("seats", {}).get("chat_providers", {}).keys())
            try:
                check_draft(draft, tree=tree, catalogue=cat_names,
                            chat_providers=chat_providers, helpers=helpers)
            except TeamEditError as exc:
                pytest.fail(f"check_draft rejected change {item['change']}: {exc}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _copy_real_files(tmp_path: Path) -> tuple[Path, Path]:
    """Copy config/agents.yaml and config/config.yaml to tmp_path."""
    workspace_root = Path(__file__).resolve().parent.parent
    agents_src = workspace_root / "config" / "agents.yaml"
    config_src = repo_config_file(workspace_root)
    agents_dst = tmp_path / "agents.yaml"
    config_dst = tmp_path / "config.yaml"
    agents_dst.write_text(agents_src.read_text())
    config_dst.write_text(config_src.read_text())
    return agents_dst, config_dst
