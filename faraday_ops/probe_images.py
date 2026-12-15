"""Does the picture path still draw? One image request per connected web helper.

`faraday probe` measures a model; it never asked for an image, so a driver change could
break generated pictures while every gate stayed green. Each helper gets one request and
the answer is reduced to counts and sizes: the PNGs themselves are not kept.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_PROMPT = "a small orange square on a plain white background"


def measure(result: dict[str, Any]) -> dict[str, Any]:
    """What a dispatcher result says about its pictures, without the paths."""
    artifacts = [str(item) for item in result.get("artifacts") or []]
    sizes = []
    for item in artifacts:
        path = Path(item)
        sizes.append(path.stat().st_size if path.is_file() else 0)
    painted = [size for size in sizes if size > 0]
    return {
        "ok": bool(painted) and str(result.get("error_code") or "NONE") in ("NONE", "none"),
        "png_count": len(painted),
        "png_bytes": sum(painted),
        "error_code": str(result.get("error_code") or "NONE"),
        "error_message": result.get("error_message"),
        "elapsed_ms": result.get("elapsed_ms"),
    }


async def probe(helpers: list[str], *, prompt: str = DEFAULT_PROMPT) -> dict[str, Any]:
    """Ask each helper for one picture; a helper that is switched off is reported, not fatal."""
    from app_wrapper.mcp_server import ask_wrapped_app

    rows: list[dict[str, Any]] = []
    for helper in helpers:
        result = await ask_wrapped_app(f"/img {prompt}", preferred_app=helper)
        rows.append({"app": helper, **measure(result)})
    drawn = [row for row in rows if row["ok"]]
    return {
        "ok": bool(drawn),
        "at": datetime.now(UTC).isoformat(),
        "model": "images",
        "prompt": prompt,
        "helpers": rows,
        "drawn": len(drawn),
    }


def run(helpers: list[str], *, prompt: str = DEFAULT_PROMPT) -> dict[str, Any]:
    return asyncio.run(probe(helpers, prompt=prompt))


def markdown(report: dict[str, Any]) -> str:
    rows = ["| Helper | Pictures | Bytes | Result |", "|---|---|---|---|"]
    for row in report["helpers"]:
        outcome = "drawn" if row["ok"] else f"{row['error_code']}"
        if row.get("error_message"):
            outcome += f": {row['error_message']}"
        rows.append(f"| `{row['app']}` | {row['png_count']} | {row['png_bytes']} | {outcome} |")
    return "\n".join(rows)
