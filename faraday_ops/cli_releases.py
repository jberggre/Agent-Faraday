"""The `faraday releases` command line surface."""
from __future__ import annotations

import argparse
import difflib
import json
import subprocess
import sys
from pathlib import Path

from . import publish_local as publish_mod
from . import releases as releases_mod
from . import tunnel_plan as tunnel_plan_mod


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

    publish_cmd = releases_sub.add_parser("publish", help="publish a site to this machine")
    publish_cmd.add_argument("app", help="the app name")
    publish_cmd.add_argument("source", help="the source folder to publish")
    publish_cmd.add_argument("--environment", required=True, choices=["preview", "production"], help="preview or production")
    publish_cmd.add_argument("--unit", help="systemd user unit to restart after publishing")
    publish_cmd.add_argument("--repo", help="git repository to read commit info from")
    publish_cmd.add_argument("--yes", action="store_true", help="approve production publishing")
    publish_cmd.add_argument("--json", action="store_true", help="print JSON")

    rollback_cmd = releases_sub.add_parser("rollback", help="roll back to a previous release")
    rollback_cmd.add_argument("app", help="the app name")
    rollback_cmd.add_argument("--to", help="the release id to roll back to")
    rollback_cmd.add_argument("--unit", help="systemd user unit to restart after rolling back")
    rollback_cmd.add_argument("--json", action="store_true", help="print JSON")

    tunnel_cmd = releases_sub.add_parser("tunnel-plan", help="plan a new public hostname on the Cloudflare tunnel")
    tunnel_cmd.add_argument("--config", required=True, help="path to the cloudflared config file")
    tunnel_cmd.add_argument("--hostname", required=True, help="the new public hostname")
    tunnel_cmd.add_argument("--port", required=True, type=int, help="the local port to route to")
    tunnel_cmd.add_argument("--yes", action="store_true", help="approve the change")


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

        if args.releases_action == "publish":
            commit = ""
            branch = ""
            subject = ""
            if getattr(args, "repo", None):
                repo = Path(args.repo)
                try:
                    commit = subprocess.run(
                        ["git", "-C", str(repo), "rev-parse", "HEAD"],
                        capture_output=True, text=True, check=True
                    ).stdout.strip()
                    branch = subprocess.run(
                        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
                        capture_output=True, text=True, check=True
                    ).stdout.strip()
                    subject = subprocess.run(
                        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
                        capture_output=True, text=True, check=True
                    ).stdout.strip()
                except subprocess.CalledProcessError:
                    pass  # Not a git repo or git failed; leave empty.

            record = publish_mod.publish(
                args.app,
                Path(args.source),
                environment=args.environment,
                commit=commit,
                branch=branch,
                subject=subject,
                unit=getattr(args, "unit", None),
                approved=getattr(args, "yes", False),
            )
            if getattr(args, "json", False):
                print(json.dumps(record, indent=2))
            else:
                print(f"published {record['id']}  {record['environment']}  {record['status']}")
            return 0

        if args.releases_action == "rollback":
            result = publish_mod.rollback(
                args.app,
                to=getattr(args, "to", None),
                unit=getattr(args, "unit", None),
            )
            if getattr(args, "json", False):
                print(json.dumps(result, indent=2))
            else:
                print(f"rolled back {result['from']} -> {result['to']}")
            return 0

        if args.releases_action == "tunnel-plan":
            config_path = Path(args.config)
            if not config_path.exists():
                print(f"error: {config_path} does not exist", file=sys.stderr)
                return 1
            original_text = config_path.read_text(encoding="utf-8")
            allowed = tunnel_plan_mod.allowed_ports()
            try:
                new_text = tunnel_plan_mod.plan_ingress(
                    original_text, args.hostname, args.port, allowed=allowed
                )
            except tunnel_plan_mod.TunnelPlanError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1

            if not args.yes:
                # Print a unified diff and the commands the owner would run.
                diff = difflib.unified_diff(
                    original_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=str(config_path),
                    tofile=f"{config_path} (planned)",
                )
                print("".join(diff))
                # The owner needs the tunnel id to route DNS.
                import yaml
                data = yaml.safe_load(original_text)
                tunnel_id = data.get("tunnel", "")
                hostname = args.hostname.lower()
                argv = tunnel_plan_mod.route_dns_argv(tunnel_id, hostname)
                print(" ".join(argv))
                print("systemctl --user restart faraday-tunnel.service")
                print("nothing was changed")
                return 0

            # With --yes, apply the change.
            try:
                backup = tunnel_plan_mod.apply(
                    config_path, new_text, approved=True
                )
                print(f"backup: {backup}")
                import yaml
                data = yaml.safe_load(original_text)
                tunnel_id = data.get("tunnel", "")
                hostname = args.hostname.lower()
                argv = tunnel_plan_mod.route_dns_argv(tunnel_id, hostname)
                print(" ".join(argv))
                print("systemctl --user restart faraday-tunnel.service")
                print("these commands are still the owner's to run")
                return 0
            except tunnel_plan_mod.TunnelPlanError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1

    except (releases_mod.ReleaseError, publish_mod.PublishError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0