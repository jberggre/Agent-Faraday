"""The `faraday plugins` command: list every hook bucket a plugin can fill."""
from __future__ import annotations

import argparse
import json
from typing import Any


def cmd_plugins(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    from . import plugin_api
    from . import plugin_config

    del args
    registry = plugin_api.load_plugins(cfg)
    from . import cli as cli_mod
    from . import plugin_commands as plugin_commands_mod
    plugin_commands_mod.report_clashes(registry, cli_mod._CORE_COMMANDS)
    merged_cfg, config_errors = plugin_config.apply(cfg, registry)
    print(
        json.dumps(
            {
                "ok": all(r["ok"] for r in registry.report),
                "loaded": [r for r in registry.report if r["ok"]],
                "failed": [r for r in registry.report if not r["ok"]],
                "commands": sorted(registry.commands),
                "tools": sorted(registry.tools),
                "jobs": sorted(registry.jobs),
                "checks": sorted(registry.checks),
                "web_tabs": sorted(registry.web_tabs),
                "console_views": sorted(registry.console_views),
                "config_sections": sorted(registry.config_sections),
                "provides": sorted(registry.provides),
                "verifiers": sorted(registry.verifiers),
                "made_kinds": sorted(registry.made_kinds),
                "sandbox_binds": sorted(registry.sandbox_binds),
                "goal_sources": sorted(registry.goal_sources),
                "site_extensions": sorted(registry.site_extensions),
                "gateway_extensions": sorted(registry.gateway_extensions),
                "cli_colors": sorted(registry.cli_colors),
                "site_supervisors": sorted(registry.site_supervisors),
                "brief_builders": sorted(registry.brief_builders),
                "cli_groups": sorted(registry.cli_groups),
                "research_backends": sorted(registry.research_backends),
                "work_sources": sorted(registry.work_sources),
                "orders_providers": sorted(registry.orders_providers),
                "revenue_providers": sorted(registry.revenue_providers),
                "autonomy_extensions": sorted(registry.autonomy_extensions),
                "knowledge_extensions": sorted(registry.knowledge_extensions),
                "probe_extensions": sorted(registry.probe_extensions),
                "config_errors": config_errors,
            },
            indent=2,
        )
    )
    return 0