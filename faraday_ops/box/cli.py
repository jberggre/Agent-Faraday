"""Faraday Box CLI entrypoint: check, explain, status, scan."""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

from .commands import render_snippet
from .config import BoxConfigError, load_box_config
from .index import scan_workspace
from .classify import classify_file
from .policy import classify
from .receipts import read_local_answer, read_receipt
from .snapshot import write_policy_snapshot


def cmd_box(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Dispatch faraday box subcommands."""
    action = getattr(args, "action", None)
    if action == "check":
        return _cmd_check(cfg, args)
    if action == "explain":
        return _cmd_explain(cfg, args)
    if action == "status":
        return _cmd_status(cfg, args)
    if action == "scan":
        return _cmd_scan(cfg, args)
    if action == "snapshot":
        return _cmd_snapshot(cfg, args)
    if action == "hook":
        return _cmd_hook(cfg, args)
    if action == "show":
        return _cmd_show(cfg, args)
    if action == "snippet":
        return _cmd_snippet(cfg, args)
    print("[faraday] unknown box action", file=sys.stderr)
    return 1


def _cmd_check(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Classify paths or stdin text against box policy."""
    try:
        load_box_config(cfg.get("box"))
    except BoxConfigError as exc:
        print(f"[faraday] box config error: {exc}", file=sys.stderr)
        return 1

    workspace = getattr(args, "workspace", None)
    targets = getattr(args, "targets", []) or ["."]
    as_json = getattr(args, "json", False)
    use_content = getattr(args, "content", False)
    results: list[dict[str, Any]] = []
    exit_code = 0

    for target in targets:
        if target == "-":
            text = sys.stdin.read()
            verdict = classify(text=text, workspace=workspace, cfg=cfg)
            results.append({"target": "<stdin>", "boxed": verdict.boxed, "confidence": verdict.confidence, "reason": verdict.reason})
        else:
            if use_content and Path(target).is_file():
                verdict = classify_file(target, workspace=workspace, cfg=cfg)
            else:
                verdict = classify(path=target, workspace=workspace, cfg=cfg)
            results.append({"target": target, "boxed": verdict.boxed, "confidence": verdict.confidence, "reason": verdict.reason})

    if as_json:
        print(json.dumps(results, indent=2))
    else:
        for r in results:
            status = "boxed" if r["boxed"] else "not boxed"
            print(f"{status} {r['target']}: {r['reason']} ({r['confidence']})")

    return exit_code


def _cmd_explain(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Explain which rule applies to a path."""
    try:
        load_box_config(cfg.get("box"))
    except BoxConfigError as exc:
        print(f"[faraday] box config error: {exc}", file=sys.stderr)
        return 1

    path = getattr(args, "path", None)
    if not path:
        print("[faraday] explain requires a path", file=sys.stderr)
        return 1

    workspace = getattr(args, "workspace", None)
    as_json = getattr(args, "json", False)
    verdict = classify(path=path, workspace=workspace, cfg=cfg)

    if as_json:
        print(json.dumps({"path": path, "boxed": verdict.boxed, "confidence": verdict.confidence, "reason": verdict.reason, "pattern": verdict.pattern}, indent=2))
    else:
        status = "boxed" if verdict.boxed else "not boxed"
        print(f"{status}: {verdict.reason} ({verdict.confidence})")
        if verdict.pattern:
            print(f"  pattern: {verdict.pattern}")

    return 0


def _cmd_status(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Print current box configuration state."""
    try:
        box_cfg = load_box_config(cfg.get("box"))
    except BoxConfigError as exc:
        print(f"[faraday] box config error: {exc}", file=sys.stderr)
        return 1

    as_json = getattr(args, "json", False)
    enabled = box_cfg.get("enabled", False)
    paths_count = len(box_cfg.get("paths", []))
    projects_from_improve = box_cfg.get("projects_from_improve", False)
    keywords_from_seats = box_cfg.get("keywords_from_seats", False)

    if as_json:
        print(json.dumps({"enabled": enabled, "paths_count": paths_count, "projects_from_improve": projects_from_improve, "keywords_from_seats": keywords_from_seats}, indent=2))
    else:
        print(f"box enabled: {enabled}")
        print(f"paths configured: {paths_count}")
        print(f"projects from improve: {projects_from_improve}")
        print(f"keywords from seats: {keywords_from_seats}")

    return 0


def _cmd_scan(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Scan workspace for boxed files."""
    try:
        load_box_config(cfg.get("box"))
    except BoxConfigError as exc:
        print(f"[faraday] box config error: {exc}", file=sys.stderr)
        return 1

    workspace = Path(args.workspace or ".")
    as_json = getattr(args, "json", False)
    refresh = getattr(args, "refresh", False)
    max_files = getattr(args, "max_files", 2000)

    report = scan_workspace(workspace, cfg=cfg, refresh=refresh, max_files=max_files)

    # Auto-refresh policy.json snapshot after scan
    write_policy_snapshot(cfg, workspaces=[workspace])

    if as_json:
        print(json.dumps(dataclasses.asdict(report), indent=2))
    else:
        print(f"scanned: {report.scanned}")
        print(f"cached: {report.cached}")
        print(f"boxed_high: {report.boxed_high}")
        print(f"boxed_medium: {report.boxed_medium}")

    return 0


def _cmd_snapshot(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Generate policy.json snapshot for shim."""
    try:
        load_box_config(cfg.get("box"))
    except BoxConfigError as exc:
        print(f"[faraday] box config error: {exc}", file=sys.stderr)
        return 1

    workspace = getattr(args, "workspace", None)
    as_json = getattr(args, "json", False)

    workspaces = [Path(workspace)] if workspace else None
    policy_path = write_policy_snapshot(cfg, workspaces=workspaces)

    # Read back the snapshot to report enabled status and workspaces
    with policy_path.open("r", encoding="utf-8") as f:
        snapshot = json.load(f)

    if as_json:
        print(json.dumps({
            "path": str(policy_path),
            "enabled": snapshot["box"]["enabled"],
            "workspaces": list(snapshot["workspace_paths"].keys()),
        }, indent=2))
    else:
        print(f"policy snapshot written: {policy_path}")
        print(f"enabled: {snapshot['box']['enabled']}")
        print(f"workspaces: {len(snapshot['workspace_paths'])}")

    return 0


def _cmd_hook(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Run hook handler for claude or agy."""
    from .hooks import run_hook_stdio

    tool = getattr(args, "tool", None)
    if not tool:
        print("[faraday] hook requires a tool argument (claude or agy)", file=sys.stderr)
        return 1

    raw_stdin = sys.stdin.buffer.read()
    exit_code, stdout, stderr = run_hook_stdio(tool, raw_stdin=raw_stdin, cfg=cfg)

    if stdout:
        print(stdout)
    if stderr:
        print(stderr, file=sys.stderr)

    return exit_code


def _cmd_show(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Show receipt and local answer for a review."""
    receipt_id = getattr(args, "id", None)
    if not receipt_id:
        print("[faraday] show requires a receipt ID", file=sys.stderr)
        return 1

    as_json = getattr(args, "json", False)
    show_pasted = getattr(args, "pasted", False)
    home = getattr(args, "home", None)

    try:
        receipt = read_receipt(receipt_id, home=home)
    except FileNotFoundError:
        print(f"[faraday] no receipt named {receipt_id!r}", file=sys.stderr)
        return 1

    try:
        local_answer = read_local_answer(receipt_id, home=home)
    except FileNotFoundError:
        local_answer = None

    if as_json:
        output = {"receipt": receipt}
        if local_answer:
            output["local_answer"] = local_answer
        print(json.dumps(output, indent=2))
    else:
        print(f"Receipt: {receipt_id}")
        print(f"  Tool: {receipt.get('tool', 'unknown')}")
        print(f"  Event: {receipt.get('event', 'unknown')}")
        print(f"  Workspace: {receipt.get('workspace', 'unknown')}")
        print(f"  Question: {receipt.get('question_redacted', 'unknown')}")
        print(f"  Items: {len(receipt.get('items', []))}")
        print(f"  Seat: {receipt.get('seat', 'unknown')}")
        print(f"  Model: {receipt.get('model', 'unknown')}")
        print(f"  Took: {receipt.get('took_s', 0):.2f}s")

        if local_answer:
            print("\nLocal answer:")
            if isinstance(local_answer, dict):
                for key, value in local_answer.items():
                    print(f"  {key}: {value}")
            else:
                print(f"  {local_answer}")

        if show_pasted:
            print("\nSafe to paste:")
            print("  [Content would be shown here if available]")

    return 0


def _cmd_snippet(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Render tool integration snippet."""
    tool = getattr(args, "tool", None)
    if not tool:
        print("[faraday] snippet requires a tool argument", file=sys.stderr)
        return 1

    as_json = getattr(args, "json", False)

    try:
        result = render_snippet(tool)
    except ValueError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1

    if as_json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Tool: {result['tool']}")
        print(f"Rung: {result['rung']}")
        print(f"\nMCP config:\n{result['mcp_config']}")
        print(f"\nInstructions:\n{result['instructions']}")
        print(f"\nText:\n{result['text']}")

    return 0