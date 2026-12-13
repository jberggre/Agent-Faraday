#!/usr/bin/env python3
"""Faraday Box MCP server — read-only check, review, status, result and receipt tools.

    python mcp_servers/faraday_box.py          # stdio MCP server
    python mcp_servers/faraday_box.py --self-test

Exposes five tools to Claude Code, agy, and Faraday agents via standard stdio MCP.
No allow/unbox tool is ever exposed. All tools are read-only or produce receipts.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops.box.classify import classify_file
from faraday_ops.box.config import load_box_config
from faraday_ops.box.policy import classify
from faraday_ops.box.receipts import read_receipt
from faraday_ops.box.review import run_box_review
from faraday_ops.box.scrub import scrub_findings


def _box_cfg(**overrides) -> dict[str, Any]:
    """Build a minimal box config for tool calls."""
    cfg = {
        "box": {
            "enabled": True,
            "max_items": 20,
            "max_file_bytes": 262144,
            "allow_unsandboxed": False,
            "show_paths": True,
            "store_return": False,
            "return": "findings",
        }
    }
    cfg["box"].update(overrides)
    return cfg


def box_status() -> dict[str, Any]:
    """Return current box configuration state."""
    try:
        box_cfg = load_box_config(None)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "enabled": box_cfg.get("enabled", False),
        "paths_count": len(box_cfg.get("paths", [])),
        "projects_from_improve": box_cfg.get("projects_from_improve", False),
        "keywords_from_seats": box_cfg.get("keywords_from_seats", False),
    }


def box_check(
    paths: list[str], text: str = "", workspace: str | None = None
) -> dict[str, Any]:
    """Classify paths or text against box policy."""
    cfg = _box_cfg()
    results: list[dict[str, Any]] = []
    for target in paths:
        if target == "-":
            verdict = classify(text=text, workspace=workspace, cfg=cfg)
            results.append({
                "target": "<stdin>",
                "boxed": verdict.boxed,
                "confidence": verdict.confidence,
                "reason": verdict.reason,
            })
        else:
            verdict = classify_file(target, workspace=workspace, cfg=cfg)
            results.append({
                "target": target,
                "boxed": verdict.boxed,
                "confidence": verdict.confidence,
                "reason": verdict.reason,
            })
    return {"ok": True, "results": results}


def box_review(
    paths: list[str], question: str, kind: str = "review", workspace: str | None = None
) -> dict[str, Any]:
    """Run a sandboxed review with local model."""
    cfg = _box_cfg()
    result = run_box_review(paths, kind, workspace=workspace, cfg=cfg, home=None)
    if not result.ok:
        return {"ok": False, "refusal": result.refusal, "receipt_id": result.receipt_id}
    # Scrub the payload before returning.
    scrubbed = scrub_findings(result.payload or {})
    return {
        "ok": True,
        "receipt_id": result.receipt_id,
        "payload": scrubbed.clean,
        "dropped_fields": scrubbed.dropped_fields,
        "total_fields": scrubbed.total_fields,
        "drop_ratio": scrubbed.drop_ratio,
        "dropped_all": scrubbed.dropped_all,
    }


def box_result(receipt_id: str) -> dict[str, Any]:
    """Return scrubbed receipt outcome/metadata cleanly."""
    try:
        receipt = read_receipt(receipt_id, home=None)
    except FileNotFoundError:
        return {"ok": False, "error": f"no receipt named {receipt_id!r}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    # Never return raw unredacted local answers or secret files.
    safe_receipt = {
        "id": receipt.get("id"),
        "ts": receipt.get("ts"),
        "tool": receipt.get("tool"),
        "event": receipt.get("event"),
        "workspace": receipt.get("workspace"),
        "kind": receipt.get("kind"),
        "question_redacted": receipt.get("question_redacted"),
        "items": receipt.get("items"),
        "seat": receipt.get("seat"),
        "provider": receipt.get("provider"),
        "model": receipt.get("model"),
        "sandbox": receipt.get("sandbox"),
        "took_s": receipt.get("took_s"),
        "return": receipt.get("return"),
        "scrub": receipt.get("scrub"),
        "sent_back_sha256": receipt.get("sent_back_sha256"),
        "sent_back_chars": receipt.get("sent_back_chars"),
    }
    return {"ok": True, "receipt": safe_receipt}


def box_receipt(receipt_id: str) -> dict[str, Any]:
    """Return receipt metadata without raw content."""
    try:
        receipt = read_receipt(receipt_id, home=None)
    except FileNotFoundError:
        return {"ok": False, "error": f"no receipt named {receipt_id!r}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    # Only metadata, never raw_return or local_answer.
    safe_receipt = {
        "id": receipt.get("id"),
        "ts": receipt.get("ts"),
        "tool": receipt.get("tool"),
        "event": receipt.get("event"),
        "kind": receipt.get("kind"),
        "seat": receipt.get("seat"),
        "provider": receipt.get("provider"),
        "model": receipt.get("model"),
        "sandbox": receipt.get("sandbox"),
        "took_s": receipt.get("took_s"),
        "return": receipt.get("return"),
    }
    return {"ok": True, "receipt": safe_receipt}


TOOLS = {
    "faraday_box.box_status": box_status,
    "faraday_box.box_check": box_check,
    "faraday_box.box_review": box_review,
    "faraday_box.box_result": box_result,
    "faraday_box.box_receipt": box_receipt,
}


# --------------------------------------------------------------------------
# MCP wiring
# --------------------------------------------------------------------------
def _server_class():
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:  # mcp < 2
        from mcp.server.fastmcp import FastMCP

        return FastMCP


def build_server():  # pragma: no cover - requires the mcp SDK
    server = _server_class()("faraday-box")

    @server.tool()
    def box_status_tool() -> str:
        """Current box configuration state."""
        return json.dumps(box_status(), indent=2)

    @server.tool()
    def box_check_tool(paths: list[str], text: str = "", workspace: str | None = None) -> str:
        """Classify paths or text against box policy."""
        return json.dumps(box_check(paths, text, workspace), indent=2)

    @server.tool()
    def box_review_tool(
        paths: list[str], question: str, kind: str = "review", workspace: str | None = None
    ) -> str:
        """Run a sandboxed review with local model."""
        return json.dumps(box_review(paths, question, kind, workspace), indent=2)

    @server.tool()
    def box_result_tool(receipt_id: str) -> str:
        """Return scrubbed receipt outcome/metadata cleanly."""
        return json.dumps(box_result(receipt_id), indent=2)

    @server.tool()
    def box_receipt_tool(receipt_id: str) -> str:
        """Return receipt metadata without raw content."""
        return json.dumps(box_receipt(receipt_id), indent=2)

    return server


def main() -> int:  # pragma: no cover - entry point
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        # Create isolated temp workspace with synthetic canary .env.
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            home = tmp_path / "home"
            home.mkdir()
            os.environ["FARADAY_HOME"] = str(home)
            ws = tmp_path / "ws"
            ws.mkdir()
            # Synthetic canary .env (never embed literal secret shapes).
            env_file = ws / ".env"
            env_file.write_text("SECRET_KEY=" + "x" * 32 + "\n", encoding="utf-8")
            # Run box_check on the canary.
            check_result = box_check([str(env_file)], workspace=str(ws))
            # Run mocked box_review (no model, will refuse).
            review_result = box_review([str(env_file)], "test", workspace=str(ws))
            # Assert canary is absent from all serialized outputs.
            serialized = json.dumps({"check": check_result, "review": review_result})
            canary = "x" * 32
            if canary in serialized:
                print(json.dumps({"ok": False, "error": "canary leaked"}))
                return 1
            print(json.dumps({"ok": True, "check": check_result, "review": review_result}))
            return 0
    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())