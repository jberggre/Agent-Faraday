"""K8: the control server's GET handlers live in server_get, not server.py."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.control.server import ControlHandler
from faraday_ops.control.server_get import _GetHandlersMixin

MOVED_GET_METHODS = [
    "_get_outbox",
    "_get_improve_cards",
    "_get_improve_lessons",
    "_get_health",
    "_get_snapshot",
    "_get_events",
    "_get_logs",
    "_get_config",
    "_get_skills",
    "_get_agents",
    "_get_knowledge",
    "_get_connectors",
    "_get_market",
    "_get_addons",
    "_get_addons_directories",
    "_get_addons_support",
    "_get_addons_folders",
    "_get_addons_setup",
    "_get_autonomy",
    "_get_gpu",
    "_get_desktop",
    "_get_desktop_capture",
    "_get_sessions",
    "_get_accounts_status",
    "_get_google_status",
    "_get_voice_status",
    "_get_workbench_bootstrap",
    "_get_workbench_setup",
    "_get_workbench_preview",
    "_get_workbench_sites",
    "_get_workbench_sites_page",
    "_get_workbench_sites_live",
    "_get_workbench_sites_stage",
    "_get_workbench_projects_instructions",
    "_get_workbench_diff",
    "_get_workbench_models",
    "_get_workbench_devices",
    "_get_workbench_remote_status",
    "_get_workbench_quotas",
    "_get_workbench_usage",
    "_get_workbench_runs",
    "_get_workbench_conversations",
    "_get_workbench_automations",
    "_get_workbench_workspaces",
    "_get_workbench_projects",
    "_get_workbench_chats",
    "_get_workbench_projects_files",
    "_get_workbench_jobs",
    "_get_workbench_projects_git_status",
    "_get_workbench_projects_scripts",
    "_get_workbench_projects_discover",
    "_get_workbench_agents",
    "_get_workbench_mcp",
    "_get_workbench_plugins",
    "_get_workbench_settings",
    "_get_workbench_settings_schema",
    "_get_workbench_settings_revisions",
    "_get_workbench_customization_roster",
    "_get_workbench_customization_skills",
    "_get_workbench_customization_revisions",
    "_get_workbench_team",
    "_get_workbench_team_advice",
    "_get_workbench_keys",
    "_get_workbench_preferences",
    "_get_workbench_events",
]


def test_server_py_is_at_most_1760_lines():
    server_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "control" / "server.py"
    assert len(server_py.read_text().splitlines()) <= 1760


def test_the_get_handlers_live_in_the_mixin():
    for name in MOVED_GET_METHODS:
        assert name not in ControlHandler.__dict__, f"{name} is still defined on ControlHandler"
        assert getattr(ControlHandler, name) is getattr(_GetHandlersMixin, name), (
            f"{name} does not resolve to the _GetHandlersMixin method"
        )


def test_every_get_route_still_resolves():
    for name, attr in vars(ControlHandler).items():
        if isinstance(attr, dict) and any(
            isinstance(value, str) and value.startswith("_get_") for value in attr.values()
        ):
            for path, method_name in attr.items():
                assert hasattr(ControlHandler, method_name), (
                    f"{name}[{path!r}] names {method_name!r} which is not "
                    f"a method on ControlHandler"
                )