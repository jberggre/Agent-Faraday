"""Tests for the team tree read model: build() and trace()."""

from __future__ import annotations

from tests.conftest import repo_config_file


# The module does not exist yet; tests start failing.


class TestTeamTreeBuild:
    """Fixture dicts that stand in for agents.yaml / config.yaml."""

    @staticmethod
    def _agents_dict():
        """Minimal agents dict matching the roster structure."""
        return {
            "dispatcher": {
                "display_name": "Front Desk",
                "model": "gemma4:12b",
                "escalation": "architect",
                "tasks": [{"id": "route_request"}, {"id": "morning_digest"}],
            },
            "vision": {
                "display_name": "Photo Desk",
                "model": "gemma4:26b-a4b",
                "escalation": "architect",
                "tasks": [{"id": "vision_triage"}],
            },
            "architect": {
                "display_name": "Lead Architect",
                "model": "deepseek-r1:14b",
                "escalation": "owner",
                "tasks": [{"id": "design_review"}, {"id": "failure_root_cause"}],
            },
            "builder": {
                "display_name": "Senior Builder & Analyst",
                "model": "qwen3.6:35b-a3b",
                "escalation": "architect",
                "tasks": [{"id": "verified_artifact"}],
            },
        }

    @staticmethod
    def _seats_cfg():
        """Seats config matching the real config.yaml shape."""
        return {
            "seats": {
                "builder": {
                    "chat": ["chat:local-builder"],
                    "delegate": ["cli:opencode-zen", "cli:copilot"],
                },
                "dispatcher": {
                    "chat": ["chat:local-dispatcher"],
                    "delegate": [],
                },
            },
            "presets": {
                "auto": ["dispatcher", "builder"],
            },
        }

    @staticmethod
    def _helpers():
        """Helper states from offload.helper_states()."""
        return [
            {"name": "opencode-zen", "state": "ready", "reason": "installed"},
            {"name": "copilot", "state": "resting", "reason": "rate limited"},
        ]

    def test_positions_hang_under_who_they_report_to(self):
        """architect reports to owner; builder, dispatcher and vision report to architect."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()

        tree = build(agents, seats_cfg, helpers)

        # Build a lookup by position id (file order: dispatcher, vision, architect, builder)
        positions_by_id = {p["id"]: p for p in tree["positions"]}

        # architect reports to owner
        assert positions_by_id["architect"]["reports_to"] == "owner"

        # builder, dispatcher and vision report to architect
        for pid in ("builder", "dispatcher", "vision"):
            assert positions_by_id[pid]["reports_to"] == "architect"

        # reports lists are in file order: architect's reports = ["dispatcher", "vision", "builder"]
        architect_reports = positions_by_id["architect"]["reports"]
        assert architect_reports == ["dispatcher", "vision", "builder"]

    def test_a_position_shows_its_seat_models_and_ordered_helpers(self):
        """seat builder gives chat == ['local-builder'] and hands_to == ['opencode-zen','copilot']."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()

        tree = build(agents, seats_cfg, helpers)
        positions_by_id = {p["id"]: p for p in tree["positions"]}

        builder_pos = positions_by_id["builder"]
        assert builder_pos["chat"] == ["local-builder"]
        assert builder_pos["hands_to"] == ["opencode-zen", "copilot"]

    def test_trace_follows_the_route_and_shows_helper_state(self):
        """routes auto -> dispatcher, builder; trace shows helper states."""
        from faraday_ops.workbench.team_tree import build, trace

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()

        tree = build(agents, seats_cfg, helpers)
        tree["routes"] = {"auto": ["dispatcher", "builder"]}

        steps = trace(tree, "auto")

        # Two positions in the route
        assert len(steps) == 2

        # First step is dispatcher
        assert steps[0]["position"] == "dispatcher"
        # Second step is builder
        assert steps[1]["position"] == "builder"

        # builder's then chain: opencode-zen (ready), copilot (resting)
        builder_then = steps[1]["then"]
        assert len(builder_then) == 2
        assert builder_then[0] == {"helper": "opencode-zen", "state": "ready"}
        assert builder_then[1] == {"helper": "copilot", "state": "resting"}

    def test_a_position_with_no_seat_has_empty_chains(self):
        """A position without a seat gets chat=[] and hands_to=[]."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        # Only builder has a seat; dispatcher does not.
        seats_cfg = {
            "seats": {
                "builder": {
                    "chat": ["chat:local-builder"],
                    "delegate": ["cli:opencode-zen"],
                }
            },
            "presets": {},
        }
        helpers = []

        tree = build(agents, seats_cfg, helpers)
        positions_by_id = {p["id"]: p for p in tree["positions"]}

        dispatcher_pos = positions_by_id["dispatcher"]
        assert dispatcher_pos["chat"] == []
        assert dispatcher_pos["hands_to"] == []

    def test_the_real_config_builds(self):
        """Load the repo's agents.yaml and config.yaml; every reports_to is owner or a position id."""
        import yaml
        from pathlib import Path

        from faraday_ops.workbench.team_tree import build

        # Locate config files relative to this test file (same project root)
        repo_root = Path(__file__).resolve().parent.parent
        agents_path = repo_root / "config" / "agents.yaml"
        config_path = repo_config_file(repo_root)

        with open(agents_path, "r") as f:
            agents_raw = yaml.safe_load(f)
        with open(config_path, "r") as f:
            config_raw = yaml.safe_load(f)

        agents_dict = agents_raw.get("agents", {})
        seats_cfg = config_raw.get("seats", {})

        # Build helper states from the config's offload section
        offload_cfg = config_raw.get("offload", {})
        providers_list = offload_cfg.get("providers", [])
        helpers = []
        for prov in providers_list:
            name = prov.get("name", "")
            state = "unknown"
            reason = ""
            if prov.get("mode") == "batch":
                state = "ready"
                reason = "configured"
            elif prov.get("mode") == "tty":
                state = "resting"
                reason = "interactive only"
            helpers.append({"name": name, "state": state, "reason": reason})

        tree = build(agents_dict, seats_cfg, helpers)
        positions_by_id = {p["id"]: p for p in tree["positions"]}
        all_ids = set(positions_by_id.keys()) | {"owner"}

        for pid, pos in positions_by_id.items():
            rt = pos["reports_to"]
            assert rt in all_ids, f"position {pid} reports_to {rt!r} is not a valid position id or 'owner'"

    def test_mandate_in_position(self):
        """A position's mandate comes from the agent's mandate field."""
        from faraday_ops.workbench.team_tree import build

        agents = {
            "architect": {
                "display_name": "Lead Architect",
                "model": "deepseek-r1:14b",
                "escalation": "owner",
                "mandate": "Design and review architecture",
                "tasks": [],
            },
        }
        seats_cfg = {"seats": {}, "presets": {}}
        helpers = []

        tree = build(agents, seats_cfg, helpers)
        positions_by_id = {p["id"]: p for p in tree["positions"]}

        assert positions_by_id["architect"]["mandate"] == "Design and review architecture"

    def test_mandate_empty_when_not_set(self):
        """When an agent has no mandate key, the position gets an empty string."""
        from faraday_ops.workbench.team_tree import build

        agents = {
            "builder": {
                "display_name": "Builder",
                "model": "qwen3.6:35b-a3b",
                "escalation": "owner",
                "tasks": [],
            },
        }
        seats_cfg = {"seats": {}, "presets": {}}
        helpers = []

        tree = build(agents, seats_cfg, helpers)
        positions_by_id = {p["id"]: p for p in tree["positions"]}

        assert positions_by_id["builder"]["mandate"] == ""

    def test_images_node_when_cfg_has_providers(self):
        """When images_cfg has providers, an Images position is appended and dispatcher reports it."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()
        images_cfg = {
            "order": ["flux", "sora"],
            "providers": {"flux": {}, "sora": {}},
        }

        tree = build(agents, seats_cfg, helpers, images_cfg)

        positions_by_id = {p["id"]: p for p in tree["positions"]}

        # Images position exists at the end
        assert "images" in positions_by_id
        img_pos = positions_by_id["images"]
        assert img_pos["name"] == "Images"
        assert img_pos["model"] == ""
        assert img_pos["reports_to"] == "dispatcher"
        assert img_pos["vision"] is False
        assert img_pos["kind"] == "images"
        assert img_pos["hands_to"] == ["flux", "sora"]
        assert img_pos["options"] == ["flux", "sora"]

        # dispatcher's reports list includes "images"
        assert "images" in positions_by_id["dispatcher"]["reports"]

    def test_images_node_absent_when_no_cfg(self):
        """Without images_cfg the tree has no Images position."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()

        tree = build(agents, seats_cfg, helpers)

        positions_by_id = {p["id"]: p for p in tree["positions"]}
        assert "images" not in positions_by_id

    def test_images_helpers_row(self):
        """Helpers list gets one row per provider with state 'unknown'."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()
        images_cfg = {
            "order": ["flux", "sora"],
            "providers": {"flux": {}, "sora": {}},
        }

        tree = build(agents, seats_cfg, helpers, images_cfg)

        helper_names = {h["name"] for h in tree["helpers"]}
        assert "flux" in helper_names
        assert "sora" in helper_names

        for h in tree["helpers"]:
            if h["name"] == "flux":
                assert h["state"] == "unknown"
            elif h["name"] == "sora":
                assert h["state"] == "unknown"

    def test_images_order_empty_means_no_providers(self):
        """When order is empty, hands_to and options are empty lists."""
        from faraday_ops.workbench.team_tree import build

        agents = self._agents_dict()
        seats_cfg = self._seats_cfg()
        helpers = self._helpers()
        images_cfg = {
            "order": [],
            "providers": {},
        }

        tree = build(agents, seats_cfg, helpers, images_cfg)

        positions_by_id = {p["id"]: p for p in tree["positions"]}
        img_pos = positions_by_id["images"]
        assert img_pos["hands_to"] == []
        assert img_pos["options"] == []


class TestTeamTreeTrace:
    """trace() tests."""

    def test_trace_with_images_in_route(self):
        """If a route includes 'images', trace shows it with empty then chain."""
        from faraday_ops.workbench.team_tree import build, trace

        agents = {
            "dispatcher": {
                "display_name": "Front Desk",
                "model": "gemma4:12b",
                "escalation": "owner",
                "tasks": [],
            },
        }
        seats_cfg = {"seats": {}, "presets": {"auto": ["dispatcher", "images"]}}
        helpers = []
        images_cfg = {
            "order": ["flux"],
            "providers": {"flux": {}},
        }

        tree = build(agents, seats_cfg, helpers, images_cfg)

        steps = trace(tree, "auto")
        assert len(steps) == 2
        assert steps[0]["position"] == "dispatcher"
        assert steps[1]["position"] == "images"
        # Images has no seat delegates so then is empty
        assert steps[1]["then"] == []


class TestWorkerManagedPositions:
    """Positions that background workers run, not a model the owner picks."""

    def test_sentinel_and_images_are_marked_worker_managed(self):
        from faraday_ops.workbench import team_tree

        agents = {
            "dispatcher": {"display_name": "Front Desk", "model": "m", "escalation": "owner"},
            "cluster_sentinel": {
                "display_name": "Cluster Health Sentinel",
                "kind": "sentinel",
                "model": "none",
                "escalation": "dispatcher",
            },
        }
        tree = team_tree.build(agents, {}, [], {"providers": {"x": {}}, "order": ["x"]})
        by_id = {p["id"]: p for p in tree["positions"]}
        assert by_id["cluster_sentinel"]["managed_by"] == "workers"
        assert by_id["images"]["managed_by"] == "workers"
        assert not by_id["dispatcher"].get("managed_by")


class TestFrontDeskShownFirstUnderOwner:
    """The front desk is drawn first under the owner; who it escalates to is unchanged."""

    def _tree(self):
        from faraday_ops.workbench.team_tree import build

        return build(
            TestTeamTreeBuild._agents_dict(),
            TestTeamTreeBuild._seats_cfg(),
            TestTeamTreeBuild._helpers(),
        )

    def test_the_front_desk_is_shown_under_the_owner(self):
        by_id = {p["id"]: p for p in self._tree()["positions"]}
        assert by_id["dispatcher"]["shown_under"] == "owner"
        assert by_id["dispatcher"]["front_desk"] is True

    def test_its_stuck_requests_still_go_to_the_lead_architect(self):
        by_id = {p["id"]: p for p in self._tree()["positions"]}
        assert by_id["dispatcher"]["reports_to"] == "architect"
        assert "dispatcher" in by_id["architect"]["reports"]

    def test_every_other_position_is_shown_under_who_it_reports_to(self):
        for pos in self._tree()["positions"]:
            if pos["id"] != "dispatcher":
                assert pos["shown_under"] == pos["reports_to"], pos["id"]
                assert pos["front_desk"] is False

    def test_the_front_desk_comes_first_even_when_listed_later(self):
        from faraday_ops.workbench.team_tree import build

        agents = TestTeamTreeBuild._agents_dict()
        # Move the front desk to the end of the file order.
        agents = {k: v for k, v in agents.items() if k != "dispatcher"} | {"dispatcher": agents["dispatcher"]}
        tree = build(agents, TestTeamTreeBuild._seats_cfg(), TestTeamTreeBuild._helpers())
        under_owner = [p["id"] for p in tree["positions"] if p["shown_under"] == "owner"]
        assert under_owner == ["dispatcher", "architect"]

    def test_the_front_desk_is_found_by_its_routing_task_not_its_name(self):
        from faraday_ops.workbench.team_tree import build

        agents = TestTeamTreeBuild._agents_dict()
        agents["reception"] = agents.pop("dispatcher")
        tree = build(agents, {"seats": {}, "presets": {}}, [])
        by_id = {p["id"]: p for p in tree["positions"]}
        assert by_id["reception"]["shown_under"] == "owner"
        assert by_id["reception"]["reports_to"] == "architect"

    def test_the_real_roster_puts_the_front_desk_first_under_the_owner(self):
        from pathlib import Path

        import yaml

        from faraday_ops.workbench.team_tree import build

        root = Path(__file__).resolve().parents[1]
        agents = yaml.safe_load((root / "config" / "agents.yaml").read_text())["agents"]
        tree = build(agents, {"seats": {}, "presets": {}}, [])
        under_owner = [p["id"] for p in tree["positions"] if p["shown_under"] == "owner"]
        assert under_owner[0] == "dispatcher"
        by_id = {p["id"]: p for p in tree["positions"]}
        assert by_id["dispatcher"]["reports_to"] == "architect"
