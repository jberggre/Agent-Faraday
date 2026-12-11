"""`faraday roster`: which helper does which job, from a terminal."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import offload as offload_mod
from . import roster as roster_mod
from . import router as router_mod


def add_roster_parser(sub: argparse._SubParsersAction) -> None:
    roster = sub.add_parser(
        "roster",
        help="which helper does which job: show, set or reset a job's helpers",
        description=(
            "Show which helpers are on for each job, or set the helpers for one job in the "
            "order Faraday should try them. A job you never set follows Faraday's default."
        ),
    )
    roster.add_argument(
        "action", nargs="?", choices=["show", "set", "reset"], default="show",
        help="show (default), set JOB HELPER..., or reset JOB",
    )
    roster.add_argument(
        "job", nargs="?", default=None,
        help=f"one of {', '.join(role.name for role in roster_mod.ROLES)}",
    )
    roster.add_argument(
        "helpers", nargs="*", default=[],
        help="for set: the helpers to switch on, in order; none switches everyone off for the job",
    )
    roster.add_argument("--json", action="store_true", help="print JSON")


def cmd_roster(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    action = args.action or "show"
    try:
        if action == "show":
            if args.json:
                print(json.dumps(roster_mod.grid(cfg), indent=2))
            else:
                print(roster_mod.describe(cfg))
            return 0
        if not args.job:
            print(f"[faraday] roster {action} needs a job", file=sys.stderr)
            return 2
        if action == "set":
            result = roster_mod.set_role(cfg, args.job, args.helpers)
        else:
            result = roster_mod.reset_role(cfg, args.job)
    except (router_mod.RoutingError, offload_mod.OffloadError) as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    if action == "set":
        on = ", ".join(result["helpers"]) or "nobody"
        print(f"{result['label']}: {on}")
    elif result["reset"]:
        print(f"{result['label']}: back to Faraday's default")
    else:
        print(f"{result['label']}: already on Faraday's default")
    for warning in result.get("warnings") or []:
        print(f"warning: {warning}")
    return 0
