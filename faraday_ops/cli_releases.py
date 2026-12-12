"""The `faraday releases` command line surface."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import releases as releases_mod


def add_releases_parser(sub: argparse._SubParsersAction) -> None:
    releases = sub.add_parser("releases", help="the release history for a site or app")
    releases_sub = releases.add_subparsers(dest="releases_action", required=True)

    list_cmd = releases_sub.add_parser("list", help="list releases for an app")
    list_cmd.add_argument("app", help="the app name")
    list_cmd.add_argument("--json", action="store_true", help="print JSON")

    show_cmd = releases_sub.add_parser("show", help="show one release")
    show_cmd.add_argument("app", help="the app name")
    show_cmd.add_argument("release_id", help="the release id")
    show_cmd.add_argument("--json", action="store_true", help="print JSON")

    history_cmd = releases_sub.add_parser("history", help="git history with release marks")
    history_cmd.add_argument("app", help="the app name")
    history_cmd.add_argument("--repo", required=True, help="the git repository")
    history_cmd.add_argument("--limit", type=int, default=30, help="max commits to show")
    history_cmd.add_argument("--json", action="store_true", help="print JSON")

    rollback_cmd = releases_sub.add_parser("rollback-options", help="what a rollback can bring back")
    rollback_cmd.add_argument("app", help="the app name")
    rollback_cmd.add_argument("--environment", default="production", help="preview or production")
    rollback_cmd.add_argument("--json", action="store_true", help="print JSON")


def cmd_releases(cfg: dict, args: argparse.Namespace) -> int:
    try:
        if args.releases_action == "list":
            releases = releases_mod.list_releases(args.app)
            if not releases:
                print(f"no releases for {args.app} yet")
                return 0
            if getattr(args, "json", False):
                print(json.dumps(releases, indent=2))
            else:
                for r in releases:
                    print(f"{r['id']}  {r['environment']}  {r['status']}  {r['commit'][:7]}  {r['subject']}")
            return 0

        if args.releases_action == "show":
            record = releases_mod.get(args.app, args.release_id)
            if getattr(args, "json", False):
                print(json.dumps(record, indent=2))
            else:
                for key, value in record.items():
                    print(f"{key}: {value}")
            return 0

        if args.releases_action == "history":
            commits = releases_mod.history(args.app, Path(args.repo), limit=args.limit)
            if getattr(args, "json", False):
                print(json.dumps(commits, indent=2))
            else:
                for commit in commits:
                    marks = " ".join(
                        f"[{r['environment']} {r['status']} {r['id']}]" for r in commit["releases"]
                    )
                    line = f"{commit['date']}  {commit['short']}  {commit['subject']}"
                    if marks:
                        line += f"  {marks}"
                    print(line)
            return 0

        if args.releases_action == "rollback-options":
            options = releases_mod.rollback_options(args.app, args.environment)
            if getattr(args, "json", False):
                print(json.dumps(options, indent=2))
            else:
                for opt in options:
                    print(f"{opt['id']}  {opt['date']}  {opt['brings_back']}")
            return 0

    except releases_mod.ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0
