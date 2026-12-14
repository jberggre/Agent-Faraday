"""FastMCP / MCPServer stdio entrypoint for Project Faraday App-Wrapper."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app_wrapper.drivers.cdp_session import get_cdp_manager  # noqa: E402
from app_wrapper.router.dispatcher import FaradayDispatcher  # noqa: E402

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp < 2
    from mcp.server.fastmcp import FastMCP

_DISPATCHER: FaradayDispatcher | None = None


def get_dispatcher() -> FaradayDispatcher:
    """Return the shared FaradayDispatcher keeping circuit states & locks across calls."""
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = FaradayDispatcher()
    return _DISPATCHER


async def ask_wrapped_app(
    prompt: str,
    preferred_app: str = "auto",
    session_mode: str = "ephemeral",
    approved: bool = False,
) -> dict[str, Any]:
    """Route and execute a prompt across wrapped consumer web apps or local Ollama."""
    mode: Literal["ephemeral", "sticky"] = "sticky" if session_mode == "sticky" else "ephemeral"
    result = await get_dispatcher().dispatch(
        prompt,
        preferred_app=preferred_app,
        session_mode=mode,
        approved=approved,
    )
    return result.model_dump(mode="json")


async def check_wrapper_health() -> dict[str, Any]:
    """Return Chrome CDP status, per-app circuit states, and enabled apps."""
    dispatcher = get_dispatcher()
    reg = dispatcher.registry
    cdp = get_cdp_manager(str(reg.get("cdp_endpoint") or "http://127.0.0.1:9222"), registry=reg)
    cdp_alive = await cdp.is_chrome_alive()
    apps = reg.get("apps", {})
    enabled_apps = [k for k, v in apps.items() if isinstance(v, dict) and v.get("enabled", False)]
    return {
        "ok": True,
        "cdp_endpoint": cdp.cdp_url,
        "chrome_cdp_alive": cdp_alive,
        "cdp_auto_launch": cdp.auto_launch,
        "cdp_headless": cdp.headless,
        "cdp_close_when_done": cdp.close_when_done,
        "permission_mode": dispatcher.permission_mode,
        "enabled_apps": enabled_apps,
        "circuits": dispatcher.get_circuit_states(),
    }


async def reset_circuit(app_key: str) -> dict[str, Any]:
    """Manually reset a tripped circuit after the user logs back in or resolves limits."""
    return get_dispatcher().reset_circuit(app_key)


def build_server() -> FastMCP:
    """Construct the faraday-app-wrapper MCP server with all three tools."""
    mcp = FastMCP("faraday-app-wrapper")
    mcp.tool()(ask_wrapped_app)
    mcp.tool()(check_wrapper_health)
    mcp.tool()(reset_circuit)
    return mcp


async def _self_test() -> dict[str, Any]:
    srv = build_server()
    tools = await srv.list_tools()
    tool_names = sorted(getattr(t, "name", "") for t in tools)
    health = await check_wrapper_health()
    return {"ok": set(tool_names) == {"ask_wrapped_app", "check_wrapper_health", "reset_circuit"}, "tools": tool_names, "health": health}


def main() -> int:  # pragma: no cover - CLI entrypoint
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        report = asyncio.run(_self_test())
        print(json.dumps(report, indent=2))
        return 0 if report.get("ok") else 1
    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
