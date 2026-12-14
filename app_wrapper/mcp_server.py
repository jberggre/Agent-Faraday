"""FastMCP / MCPServer stdio entrypoint for Project Faraday App-Wrapper."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app_wrapper.drivers.cdp_session import get_cdp_manager  # noqa: E402
from app_wrapper.router._ollama import fetch_ollama_models, pick_best_model  # noqa: E402
from app_wrapper.router.dispatcher import FaradayDispatcher  # noqa: E402

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp < 2
    from mcp.server.fastmcp import FastMCP

_DISPATCHER: FaradayDispatcher | None = None
_PREFERRED_ALIASES = {
    "gemini": "gemini_web",
    "copilot": "copilot_web",
    "local": "local_ollama",
    "desktop": "desktop_native",
}


def _circuit_state_file() -> Path:
    data_dir = os.environ.get("FARADAY_DATA_DIR", "").strip()
    base = Path(data_dir) if data_dir else (Path.home() / ".faraday" / "data")
    return base / "app_wrapper_circuits.json"


def get_dispatcher() -> FaradayDispatcher:
    """Return the shared FaradayDispatcher keeping circuit states & locks across calls."""
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = FaradayDispatcher(state_path=_circuit_state_file())
    return _DISPATCHER


async def ask_wrapped_app(
    prompt: str,
    preferred_app: Literal[
        "auto",
        "gemini_web",
        "copilot_web",
        "local_ollama",
        "desktop_native",
        "gemini",
        "copilot",
        "local",
        "img",
    ] = "auto",
    session_mode: Literal["ephemeral", "sticky"] = "ephemeral",
    approved: bool = False,
) -> dict[str, Any]:
    """Route and execute a prompt across wrapped consumer web apps or local Ollama."""
    mode: Literal["ephemeral", "sticky"] = "sticky" if session_mode == "sticky" else "ephemeral"
    pref = str(preferred_app or "auto").strip()
    effective_prompt = str(prompt or "").strip()
    if pref.lower() in ("img", "image"):
        pref = "gemini_web"
        if effective_prompt and not effective_prompt.lower().startswith("/img"):
            effective_prompt = f"/img {effective_prompt}"
    else:
        pref = _PREFERRED_ALIASES.get(pref.lower(), pref)

    try:
        result = await get_dispatcher().dispatch(
            effective_prompt,
            preferred_app=pref,
            session_mode=mode,
            approved=approved,
        )
        return result.model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001 - return structured error instead of crashing MCP transport
        return {
            "app": pref or "auto",
            "text": "",
            "artifacts": [],
            "error_code": "UNKNOWN",
            "error_message": str(exc),
            "fallback_used": False,
            "elapsed_ms": 0,
        }


async def check_wrapper_health() -> dict[str, Any]:
    """Return Chrome CDP status, Ollama availability, per-app circuit states, and enabled apps."""
    dispatcher = get_dispatcher()
    reg = dispatcher.registry
    cdp = get_cdp_manager(str(reg.get("cdp_endpoint") or "http://127.0.0.1:9222"), registry=reg)
    cdp_alive = await cdp.is_chrome_alive()
    chrome_found = bool(shutil.which(cdp.chrome_binary) or Path(cdp.chrome_binary).is_file())
    ollama_ep = str(reg.get("ollama_endpoint") or "http://127.0.0.1:11434").rstrip("/")
    ollama_models = await fetch_ollama_models(ollama_ep, timeout_s=2.0)
    router_pref = str(reg.get("router_model") or "gemma4:12b")
    resolved_router = pick_best_model(router_pref, ollama_models) if ollama_models else router_pref

    apps = reg.get("apps", {})
    enabled_apps = [k for k, v in apps.items() if isinstance(v, dict) and v.get("enabled", False)]
    return {
        "ok": True,
        "cdp_endpoint": cdp.cdp_url,
        "chrome_cdp_alive": cdp_alive,
        "chrome_binary_found": chrome_found,
        "cdp_auto_launch": cdp.auto_launch,
        "cdp_headless": cdp.headless,
        "cdp_close_when_done": cdp.close_when_done,
        "ollama_alive": bool(ollama_models),
        "resolved_router_model": resolved_router,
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
    return {
        "ok": set(tool_names) == {"ask_wrapped_app", "check_wrapper_health", "reset_circuit"},
        "tools": tool_names,
        "health": health,
    }


def main() -> int:  # pragma: no cover - CLI entrypoint
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        report = asyncio.run(_self_test())
        print(json.dumps(report, indent=2))
        return 0 if report.get("ok") else 1
    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
