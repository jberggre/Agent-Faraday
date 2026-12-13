"""Add box parser to cli_parsers."""
from __future__ import annotations

import argparse


def add_box_parser(sub: argparse._SubParsersAction) -> None:
    """Register the box subcommand and its actions."""
    box = sub.add_parser("box", help="Faraday Box: sandboxed file review and policy enforcement")
    box_sub = box.add_subparsers(dest="action", required=True, metavar="ACTION")

    check = box_sub.add_parser("check", help="classify paths or stdin text against box policy")
    check.add_argument("--json", action="store_true", help="output as JSON")
    check.add_argument("--content", action="store_true", help="scan file content, not just path")
    check.add_argument("--workspace", default=None, help="workspace directory for path classification")
    check.add_argument("targets", nargs="*", help="paths to classify, or '-' for stdin")

    explain = box_sub.add_parser("explain", help="explain which rule applies to a path")
    explain.add_argument("--json", action="store_true", help="output as JSON")
    explain.add_argument("--workspace", default=None, help="workspace directory for path classification")
    explain.add_argument("path", help="the path to explain")

    status = box_sub.add_parser("status", help="show current box configuration state")
    status.add_argument("--json", action="store_true", help="output as JSON")

    scan = box_sub.add_parser("scan", help="scan workspace for boxed files")
    scan.add_argument("--json", action="store_true", help="output as JSON")
    scan.add_argument("--refresh", action="store_true", help="force re-scan, ignore cache")
    scan.add_argument("--max-files", type=int, default=2000, help="maximum files to scan")
    scan.add_argument("workspace", nargs="?", default=None, help="workspace directory to scan")

    snapshot = box_sub.add_parser("snapshot", help="generate policy.json snapshot for shim")
    snapshot.add_argument("--json", action="store_true", help="output as JSON")
    snapshot.add_argument("--workspace", default=None, help="workspace directory for path classification")

    hook = box_sub.add_parser("hook", help="run hook handler for claude or agy")
    hook.add_argument("tool", choices=["claude", "agy"], help="hook tool to run")

    show = box_sub.add_parser("show", help="show receipt and local answer for a review")
    show.add_argument("id", help="receipt ID to show")
    show.add_argument("--json", action="store_true", help="output as JSON")
    show.add_argument("--pasted", action="store_true", help="show safe-to-paste section")

    snippet = box_sub.add_parser("snippet", help="render tool integration snippet")
    snippet.add_argument("tool", choices=["cursor", "windsurf", "cline", "kilo"], help="target tool")
    snippet.add_argument("--json", action="store_true", help="output as JSON")

    install = box_sub.add_parser("install", help="install Box hooks, MCP, and skills")
    install.add_argument("--yes", action="store_true", help="skip confirmation prompt")
    install.add_argument("--dry-run", action="store_true", help="preview without writing")
    install.add_argument("--tools", nargs="*", help="specific tools to install (default: all)")
    install.add_argument("--json", action="store_true", help="output as JSON")

    uninstall = box_sub.add_parser("uninstall", help="remove Box hooks, MCP, and skills")
    uninstall.add_argument("--json", action="store_true", help="output as JSON")

    doctor = box_sub.add_parser("doctor", help="check Box readiness and trust rungs")
    doctor.add_argument("--json", action="store_true", help="output as JSON")

    profile = box_sub.add_parser("profile", help="show or set Box profile")
    profile_sub = profile.add_subparsers(dest="profile_action", required=True)
    profile_show = profile_sub.add_parser("show", help="show current profile")
    profile_show.add_argument("--json", action="store_true", help="output as JSON")
    profile_set = profile_sub.add_parser("set", help="set profile or individual keys")
    profile_set.add_argument("preset", nargs="?", help="preset name (strict, balanced, audit)")
    profile_set.add_argument("keys", nargs="*", help="key=value pairs")
    profile_set.add_argument("--json", action="store_true", help="output as JSON")

    prove = box_sub.add_parser("prove", help="run canary proof harness for claude or agy")
    prove.add_argument("tool", choices=["claude", "agy"], help="tool to prove")
    prove.add_argument("--latency", action="store_true", help="measure hook latency percentiles (default: enabled)")
    prove.add_argument("--no-latency", action="store_true", help="skip hook latency measurement")
    prove.add_argument("--live", action="store_true", help="run against real CLI binary")
    prove.add_argument("--json", action="store_true", help="output as JSON")
    prove.add_argument("--out", default=None, help="directory for proof markdown file")

    shim_status = box_sub.add_parser("shim-status", help="check Tier A shim promotion readiness")
    shim_status.add_argument("--json", action="store_true", help="output as JSON")
    shim_status.add_argument("--min-samples", type=int, default=20, help="minimum shadow samples required")