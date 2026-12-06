"""Command line surface.

    python -m faraday_ops check                 # one health sweep, alert if needed
    python -m faraday_ops supervise --once      # one watchdog tick (timer-friendly)
    python -m faraday_ops supervise             # keep watching
    python -m faraday_ops notify-test           # prove Telegram works
    python -m faraday_ops agents                # the roster and its tasks
    python -m faraday_ops agents --lint         # fail on a drifted contract
    python -m faraday_ops refresh               # daily upkeep (cron 02:30)
    python -m faraday_ops reflect --dry-run     # weekly self-audit prompt
    python -m faraday_ops memory --init         # create or migrate knowledge.db
    python -m faraday_ops offload --doctor      # which free CLI agents are usable
    python -m faraday_ops offload --scoreboard  # which provider actually lands work
    python -m faraday_ops needs-owner           # decisions waiting on the owner
    python -m faraday_ops telegram status       # bot, allowlist, last update, sessions
    python -m faraday_ops telegram serve        # inbound Telegram: message -> agent -> reply
    python -m faraday_ops self-build --dry-run   # what the night shift would do
    python -m faraday_ops self-build --backlog   # the measured backlog, no model
    python -m faraday_ops completion bash       # tab completion for the faraday command
    python -m faraday_ops --version             # the version, from the package itself
    python -m faraday_ops node listen            # hub: wait for a second machine
    python -m faraday_ops node token             # hub: print the shared token
    python -m faraday_ops node issue --name mac  # hub: a token that can only act as mac
    python -m faraday_ops node join --hub URL --name mac   # prompts; or --token-file
    python -m faraday_ops node serve             # node: register and host sites
    python -m faraday_ops node deploy --site ./public --node mac  # publish a site

Exit codes: 0 healthy, 1 degraded or failed.
"""
from __future__ import annotations

import signal
import argparse
import contextlib
import io
import json
import os
import re
import platform
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import __version__
from .app_launcher import APP_PATH, open_app
from . import active_agents as active_agents_mod
from . import agents as agents_mod
from . import authwatch as authwatch_mod
from . import benchmark as benchmark_mod
from . import budget as budget_mod
from . import color as color_mod
from . import completion as completion_mod
from . import config as config_mod
from . import daemon as daemon_mod
from . import desktop as desktop_mod
from . import desktop_probe as desktop_probe_mod
from .eye import run as eye_run
from . import goals as goals_mod
from . import google_read as google_read_mod
from .improve import scan as improve_scan_mod
from .improve import apply as improve_apply_mod
from .improve import cycle as improve_cycle_mod
from .improve import report as improve_report_mod
from .improve import lessons as improve_lessons_mod
from .improve.store import (
    ApprovalError as ImproveApprovalError,
    OpportunityStore,
    StoreError as ImproveStoreError,
    TransitionError as ImproveTransitionError,
)
from .outbox import Outbox, OutboxError, transports as outbox_transports
from . import init_wizard
from . import knowledge as knowledge_mod
from . import needs_owner as needs_owner_mod
from . import offload as offload_mod
from . import reflect as reflect_mod
from . import refresh as refresh_mod
from . import retention as retention_mod
from . import sprint as sprint_mod
from . import telemetry as telemetry_mod
from . import verbosity as verbosity_mod
from . import watchlog as watchlog_mod
from . import watchman as watchman_mod
from . import work_queue as work_queue_mod
from . import worker as worker_mod
from .backup import (
    BackupError,
    create_state_snapshot,
    drill_state_snapshot,
    latest_state_snapshot,
    snapshot,
    verify_state_snapshot,
)
from .brief import build_brief
from .health import Severity, run_checks, worst
from .notify import (
    AlertDispatcher,
    Notifier,
    NotifyError,
    RecordingNotifier,
    TelegramNotifier,
)
from . import plugin_api
from .tunnel import TunnelConfig, TunnelSupervisor


_ledger_mod = plugin_api.provided("ledger")
_orders_mod = plugin_api.provided("orders")
_site_mod = plugin_api.provided("site")
_shop_cli = plugin_api.provided("shop_cli")

Ledger = getattr(_ledger_mod, "Ledger", None)
OrderBook = getattr(_orders_mod, "OrderBook", None)
SiteSupervisor = getattr(_site_mod, "SiteSupervisor", None)
money = getattr(_ledger_mod, "money", None)


def _max_steps_type(value: str) -> int:
    """Validate --max-steps is an integer in 1..400."""
    n = int(value)
    if n < 1 or n > 400:
        raise argparse.ArgumentTypeError(
            f"--max-steps must be between 1 and 400; got {n}"
        )
    return n


def _tries_type(value: str) -> int:
    """Validate --tries is a whole number of at least 1."""
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be a whole number of at least 1")
    return n


def build_notifier(cfg: dict) -> Notifier:
    settings = config_mod.telegram_settings(cfg)
    token = os.environ.get(settings["token_env"], "")
    chat = os.environ.get(settings["chat_env"], "")
    if token and chat:
        return TelegramNotifier(token, chat)
    verbosity_mod.info(
        f"[faraday] {settings['token_env']}/{settings['chat_env']} not set; "
        "alerts will be printed, not sent"
    )
    return RecordingNotifier()


def cmd_bootcheck(cfg: dict, args: argparse.Namespace) -> int:
    """After a restart: confirm every always-on service is up, restart any that is not, report."""
    from . import bootcheck

    report = bootcheck.run(cfg, wait_s=args.wait_s, restart=not args.no_restart)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
    else:
        for unit in report["units"]:
            mark = "ok " if unit["state"] == "active" else "FAIL"
            note = " (restarted)" if unit["restarted"] else ""
            print(f"{mark} {unit['name']}: {unit['state']}{note}")
        print(f"{'ok ' if report['ollama'] else 'FAIL'} model server")
        print(f"{'ok ' if report['gpu_readable'] else 'FAIL'} GPU readable")
        for problem in report["problems"]:
            print(f"problem: {problem}", file=sys.stderr)
    return 0 if report["ok"] else 1


def cmd_ok(cfg: dict, args: argparse.Namespace) -> int:
    """The one command to run after a restart: check everything, fix what it can, say what is left."""
    from . import bootcheck

    result = bootcheck.all_good(cfg, restart=True)
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print("\n".join(result["lines"]))
    if args.campaign:
        if result["ok"]:
            print("\n" + bootcheck.start_campaign())
        else:
            print("\nNot starting the campaign while something is down.")
    return 0 if result["ok"] else 1


def cmd_check(cfg: dict, args: argparse.Namespace) -> int:
    specs = config_mod.health_specs(cfg)
    if not specs:
        print("[faraday] no health checks could be derived from config", file=sys.stderr)
        return 1
    findings = run_checks(specs)

    notifier = build_notifier(cfg)
    settings = config_mod.telegram_settings(cfg)
    dispatcher = AlertDispatcher(
        notifier,
        persona=str(settings["persona"]),
        dedupe_window_s=float(settings["dedupe_window_s"]),
    )
    result = dispatcher.dispatch(findings)
    ok = worst([f.severity for f in findings]) is not Severity.CRITICAL
    if args.json:
        payload: dict[str, object] = {
            "ok": ok,
            "findings": [finding.as_dict() for finding in findings],
            "alert": result.reason,
        }
        if isinstance(notifier, RecordingNotifier) and notifier.messages:
            payload["printed"] = list(notifier.messages)
        print(json.dumps(payload, indent=2))
        return 0 if ok else 1

    for finding in findings:
        print(f"  [{finding.severity.value:>8}] {finding.check}: {finding.detail}")
    if isinstance(notifier, RecordingNotifier) and notifier.messages:
        print("\n" + "\n".join(notifier.messages))
    if result.reason == "not_delivered":
        print("[faraday] alert: printed only — no delivery channel configured")
    else:
        print(f"[faraday] alert: {result.reason}")
    return 0 if ok else 1


def cmd_supervise(cfg: dict, args: argparse.Namespace) -> int:
    if SiteSupervisor is None:
        return 0
    from . import paths
    from .watchdog_latch import WatchdogLatch

    notifier = build_notifier(cfg)
    # The latch owns the one-alert/one-recovery contract. Passing the notifier
    # to the supervisors as well would send a second message for the same edge.
    supervisor = SiteSupervisor(config_mod.site_config(cfg), notifier=None)
    latch = WatchdogLatch(paths.state_file("watchdog-latch.json"), notifier)
    interval = float(config_mod.get(cfg, "operator", "health_interval_s", default=60) or 60)

    tunnel_cfg_raw = config_mod.get(cfg, "operator", "tunnel")
    tunnel_supervisor: TunnelSupervisor | None = None
    if tunnel_cfg_raw:
        # Absent means no tunnel to watch. A bare `true` still watches the
        # default unit; a mapping names its own.
        settings = tunnel_cfg_raw if isinstance(tunnel_cfg_raw, dict) else {}
        tc = TunnelConfig(
            unit=str(settings.get("unit") or "cloudflared-tunnel.service"),
            alert_down_only=True,
        )
        tunnel_supervisor = TunnelSupervisor(tc, notifier=None)

    def tick() -> int:
        site_result = supervisor.supervise_once()
        print(f"[faraday] site: {site_result.action} — {site_result.detail} (restarts {site_result.restarts})")
        site_healthy = site_result.action in {"healthy", "started", "restarted", "stopped"}
        site_transient = site_result.action == "probe_flaky"
        details = f"site {site_result.action}: {site_result.detail}"
        condition = f"site={site_result.action}"

        tunnel_healthy = True
        if tunnel_supervisor is not None:
            t_res = tunnel_supervisor.tick()
            print(f"[faraday] tunnel: {t_res.action} — {t_res.detail}")
            tunnel_healthy = bool(t_res.healthy)
            details += f"; tunnel {t_res.action}: {t_res.detail}"
            condition += f";tunnel={t_res.action}"

        if site_transient and tunnel_healthy:
            # A single probe miss is deliberately not a fault. Keep the latch
            # failing state unchanged (or healthy) and do not send an edge.
            transient = latch.observe_transient(details)
            print(
                f"[faraday] watchdog: transient (site probe miss; "
                f"{'still failing' if not transient.healthy else 'not yet failing'})"
            )
            return 0 if transient.healthy else 1

        healthy = site_healthy and tunnel_healthy
        transition = latch.observe(healthy, details, condition=condition)
        if transition.changed:
            state = "recovery" if healthy else "alert"
            delivery = "delivered" if transition.delivered else "not delivered"
            evidence = (
                f" (telegram message_id={transition.message_id})"
                if transition.message_id is not None
                else ""
            )
            print(f"[faraday] watchdog {state}: {delivery}{evidence}")
        if site_result.action == "restarted" and not transition.changed:
            # The latch owns edge alerts. A successful restart that does not
            # close a previously recorded failure still needs a one-off notice;
            # otherwise the restart is invisible when the first observed tick is
            # already the successful restart.
            notice = latch.announce(
                f"Faraday: {config_mod.SITE_LABEL} restarted — {site_result.detail}"
            )
            delivery = "delivered" if notice.delivered else "not delivered"
            evidence = (
                f" (telegram message_id={notice.message_id})"
                if notice.message_id is not None
                else ""
            )
            print(f"[faraday] watchdog restart notice: {delivery}{evidence}")
        return 0 if healthy else 1

    if getattr(args, "once", False):
        return tick()
    try:
        while True:
            tick()
            time.sleep(interval)
    except KeyboardInterrupt:
        supervisor.stop()
        return 0


def cmd_notify_test(cfg: dict, args: argparse.Namespace) -> int:
    notifier = build_notifier(cfg)
    try:
        notifier.send("Faraday: notification path is working.")
    except NotifyError as exc:
        if args.json:
            print(json.dumps({"ok": False, "delivered": False, "error": str(exc)}, indent=2))
        else:
            print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    if not getattr(notifier, "delivers", True):
        # The whole point of this probe is to prove a human can be reached.
        settings = config_mod.telegram_settings(cfg)
        reason = (
            "not delivered: the message was only printed. Set "
            f"{settings['token_env']} and {settings['chat_env']}, then run again."
        )
        if args.json:
            print(json.dumps({"ok": False, "delivered": False, "reason": reason}, indent=2))
        else:
            print(f"[faraday] {reason}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"ok": True, "delivered": True}, indent=2))
    else:
        print("[faraday] test message sent")
    return 0


def cmd_brief(cfg: dict, args: argparse.Namespace) -> int:
    shop_brief = plugin_api.provided("shop_brief")

    # Always read ledger/order data so the shop_brief pack can use it.
    if Ledger is None or OrderBook is None or money is None:
        open_orders: list = []
        counts: dict[str, int] = {}
        company_net: str | None = None
        family_net: str | None = None
        tax_held: str | None = None
    else:
        ledger = Ledger(config_mod.ledger_path(cfg))
        book = OrderBook(config_mod.order_book_path(cfg))
        today = date.today()
        company = ledger.summary("company", year=today.year, month=today.month)
        family = ledger.summary("family", year=today.year, month=today.month)
        open_orders = book.open_orders(limit=200)
        counts = book.counts_by_status()
        company_net = str(company["net"])
        family_net = str(family["net"])
        tax_held = money(int(company["tax_held_cents"]))

    findings = run_checks(config_mod.health_specs(cfg))

    if shop_brief is not None:
        text = shop_brief.build_brief(
            persona=args.persona,
            findings=findings,
            open_orders=len(open_orders),
            orders_by_status=counts,
            company_net=company_net,
            family_net=family_net,
            tax_held=tax_held,
            pending_prints=[o.title for o in open_orders if o.status == "printing"],
        )
    else:
        text = build_brief(
            persona=args.persona,
            findings=findings,
        )
    sent = False
    if not args.json:
        print(text)
    if getattr(args, "send", False):
        build_notifier(cfg).send(text)
        sent = True
        verbosity_mod.info("[faraday] brief sent")
    if args.json:
        print(json.dumps({"persona": args.persona, "text": text, "sent": sent}, indent=2))
    return 0


def _site_backup(cfg: dict) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Databases and folders of the site that a restore needs, named in `backup.site_*`.

    Paths are relative to `operator.site.cwd` and must stay inside it. Databases are copied with
    VACUUM INTO like the others; folder files go under `site/<dir>/`. Unnamed or missing entries are skipped.
    """
    cwd_raw = config_mod.get(cfg, "operator", "site", "cwd", default="")
    if not cwd_raw:
        return [], []
    root = Path(str(cwd_raw)).expanduser().resolve()

    def inside(relative: object) -> Path | None:
        text = str(relative or "").strip()
        if not text or Path(text).is_absolute() or ".." in Path(text).parts:
            return None
        target = (root / text).resolve()
        return target if target == root or target.is_relative_to(root) else None

    databases: list[Path] = []
    for relative in config_mod.get(cfg, "backup", "site_databases", default=[]) or []:
        path = inside(relative)
        if path is not None and path.is_file():
            databases.append(path)
    files: list[tuple[Path, str]] = []
    for relative in config_mod.get(cfg, "backup", "site_dirs", default=[]) or []:
        folder = inside(relative)
        if folder is None or not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root):
                files.append((path, f"site/{path.relative_to(root).as_posix()}"))
    return databases, files


def _backup_extra_files(cfg: dict) -> list[tuple[Path, str]]:
    """The harness and owner files a restore needs, excluding every secret.

    Sessions, daemon declarations, routing, the watchdog latch and the goals
    file live outside the operator data directory. They are copied by explicit
    path so tokens, leases, sockets and secrets.env can never be swept in.
    """
    from . import paths as paths_mod

    home = paths_mod.home()
    extra: list[tuple[Path, str]] = []
    for path in sorted((home / "sessions").glob("*.json")):
        if path.is_file():
            extra.append((path, f"sessions/{path.name}"))
    for path in sorted((home / "memories").glob("*.md")):
        if path.is_file():
            extra.append((path, f"memories/{path.name}"))
    for name, relative in (
        ("daemons.json", "harness/daemons.json"),
        ("routing.json", "harness/routing.json"),
    ):
        path = home / name
        if path.is_file():
            extra.append((path, relative))
    for path in sorted((home / "state").glob("*.json")):
        if path.is_file():
            extra.append((path, f"harness/state/{path.name}"))
    audit = home / "logs" / "control-audit.jsonl"
    if audit.is_file():
        extra.append((audit, "journals/harness/control-audit.jsonl"))
    goals_raw = config_mod.get(cfg, "daemon", "goals_file", default="")
    if goals_raw:
        goals = Path(str(goals_raw)).expanduser()
        if goals.is_file():
            extra.append((goals, f"goals/{goals.name}"))
    return extra


def cmd_backup(cfg: dict, args: argparse.Namespace) -> int:
    # One resolver, the same one memory and every daemon use, so a FARADAY_DB
    # override is never silently ignored by the backup command.
    explicit = getattr(args, "path", None)
    data_dir = config_mod.data_dir(cfg)
    verify_path = getattr(args, "verify", None)
    drill_path = getattr(args, "drill", None)
    state = bool(getattr(args, "state", False))
    if drill_path is not None:
        if state or explicit or verify_path is not None:
            print(
                "[faraday] --drill cannot be combined with --state, --path or --verify",
                file=sys.stderr,
            )
            return 2
        target = (
            latest_state_snapshot(data_dir / "backups")
            if drill_path == "latest"
            else Path(str(drill_path)).expanduser()
        )
        if target is None:
            print(
                f"[faraday] no state snapshot in {data_dir / 'backups'}",
                file=sys.stderr,
            )
            return 1
        result = drill_state_snapshot(target)
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    if verify_path is not None:
        if state or explicit:
            print(
                "[faraday] --verify cannot be combined with --state or --path",
                file=sys.stderr,
            )
            return 2
        target = (
            latest_state_snapshot(data_dir / "backups")
            if verify_path == "latest"
            else Path(str(verify_path)).expanduser()
        )
        if target is None:
            print(
                f"[faraday] no state snapshot in {data_dir / 'backups'}",
                file=sys.stderr,
            )
            return 1
        result = verify_state_snapshot(target)
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    if state:
        if explicit:
            print("[faraday] --state cannot be combined with --path", file=sys.stderr)
            return 2
        from . import paths as paths_mod

        try:
            target = create_state_snapshot(
                data_dir,
                config_mod.REPO_ROOT / "config",
                data_dir / "backups",
                keep=int(getattr(args, "keep", 7)),
                extra_databases=[paths_mod.workbench_db(), *_site_backup(cfg)[0]],
                extra_files=[*_backup_extra_files(cfg), *_site_backup(cfg)[1]],
            )
        except BackupError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(json.dumps(target.as_dict(), indent=2))
        return 0
    db = Path(str(explicit)).expanduser() if explicit else knowledge_mod.database_path()
    try:
        target = snapshot(db, data_dir / "backups", keep=int(args.keep))
    except BackupError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    print(f"[faraday] snapshot: {target}")
    return 0


def cmd_agents(cfg: dict, args: argparse.Namespace) -> int:
    if args.run:
        name, _, task_id = args.run.partition(":")
        if not name or not task_id:
            print("[faraday] --run wants agent:task_id", file=sys.stderr)
            return 2
        from . import runner as runner_mod

        result = runner_mod.run_agent(cfg, name, task_id, args.request)
        if not result["ok"]:
            print(f"[faraday] {result['reason']}", file=sys.stderr)
            return 1
        print(result["text"])
        return 0

    if args.install_skills:
        from . import hermes_skills

        try:
            report = hermes_skills.install(args.dest)
        except (agents_mod.RosterError, OSError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        for path in report["removed"]:
            print(f"  [stale] {path}")
        print(f"[faraday] installed {len(report['written'])} skills into {report['dest']}")
        return 0

    try:
        roster = agents_mod.load_roster()
    except agents_mod.RosterError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1

    if args.lint:
        problems = agents_mod.lint(roster)
        pending = agents_mod.pending_requirements(roster)
        if args.json:
            payload = {"ok": not problems, "problems": problems, "planned": pending}
            print(json.dumps(payload, indent=2))
            return 1 if problems else 0
        for problem in problems:
            print(f"  [FAIL]  {problem}")
        for item in pending:
            print(f"  [planned] {item} (declared skill dependency, not in the repo yet)")
        if problems:
            return 1
        tasks = sum(len(agent.tasks) for agent in roster.agents.values())
        skills = sum(len(agent.skills) for agent in roster.agents.values())
        print(
            f"[faraday] roster ok: {len(roster.agents)} agents, {tasks} tasks, "
            f"{skills} skills, {len(roster.owner_only)} owner-only tools"
        )
        return 0

    if args.brief:
        name, _, task_id = args.brief.partition(":")
        if not name or not task_id:
            print("[faraday] --brief takes agent:task_id", file=sys.stderr)
            return 2
        try:
            print(agents_mod.brief(roster, name, task_id))
        except agents_mod.RosterError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        return 0

    if args.show:
        try:
            agent = roster.get(args.show)
        except agents_mod.RosterError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(json.dumps(agent.as_dict(), indent=2))
        return 0

    if args.json:
        print(
            json.dumps(
                {
                    "agents": [agent.as_dict() for agent in roster.agents.values()],
                    "owner_only": sorted(roster.owner_only),
                },
                indent=2,
            )
        )
        return 0

    print(f"{'agent':<18} {'kind':<10} {'model':<20} {'tasks':<6} {'tools':<6} skills")
    for agent in roster.agents.values():
        print(
            f"{agent.name:<18} {agent.kind:<10} {agent.model:<20} "
            f"{len(agent.tasks):<6} {len(agent.tools):<6} {', '.join(agent.skills)}"
        )
    print("\nDetailed brief: python -m faraday_ops agents --brief <agent>:<task>")
    return 0


def cmd_refresh(cfg: dict, args: argparse.Namespace) -> int:
    report = refresh_mod.run(
        goals_source=goals_mod.goals_path(cfg),
        goals_backup_dir=config_mod.data_dir(cfg) / "goals-backup",
    )
    print(json.dumps(report, indent=2))
    print(f"[faraday] {refresh_mod.snapshot_report(report)}")
    return 0 if report["ok"] else 1


def cmd_retention(cfg: dict, args: argparse.Namespace) -> int:
    """Bounded pruning, dry run unless --apply is given (this deletes data)."""
    report = retention_mod.run(cfg, apply=bool(getattr(args, "apply", False)))
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def cmd_reflect(cfg: dict, args: argparse.Namespace) -> int:
    try:
        result = reflect_mod.run(cfg, dry_run=args.dry_run, since_hours=args.since_hours)
    except (reflect_mod.ReflectionError, config_mod.ConfigError) as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        print(result.get("prompt") or "")
        verbosity_mod.info(
            f"[faraday] {result.get('reason')} ({result['failures']} failure(s) in window)"
        )
        return 0
    if config_mod.get(cfg, "improve", "enabled", default=False) is True:
        result["improve_cycle"] = improve_cycle_mod.cycle(cfg, kind="weekly")
    printable = {key: value for key, value in result.items() if key != "prompt"}
    print(json.dumps(printable, indent=2))
    return 0 if result.get("ok") else 1


def cmd_learn(cfg: dict, args: argparse.Namespace) -> int:
    from . import learn as learn_mod
    return learn_mod.run_learn(cfg, args)


def cmd_gpu(cfg: dict, args: argparse.Namespace) -> int:
    """Today's GPU-minute budget: look at it, extend it by a step, or start the day over."""
    step = budget_mod.extend_step(cfg)

    def show(summary: dict) -> None:
        print(json.dumps({**summary, "extend_step_minutes": step}, indent=2))

    day = budget_mod.local_day(cfg)
    if args.action == "status":
        state = budget_mod.load_state(cfg)
        show({"day": day, "spent": budget_mod.spent_minutes(state, day), "cap": budget_mod.daily_cap(cfg),
              "extra": budget_mod.extra_minutes(state, day),
              "remaining": round(max(0.0, budget_mod.daily_cap(cfg) - budget_mod.spent_minutes(state, day)), 2)})
        return 0
    if args.action == "extend":
        try:
            show(budget_mod.extend(cfg, args.minutes if args.minutes is not None else step))
        except (ValueError, budget_mod.BudgetError) as exc:
            print(f"[faraday] gpu extend: {exc}", file=sys.stderr)
            print(f"gpu extend refused: {exc}")
            return 2
        return 0
    if not args.yes:
        print("gpu reset starts today's count over (the old one is kept as a backup); add --yes to do it")
        return 2
    show(budget_mod.reset_today(cfg))
    return 0


def cmd_review(cfg: dict, args: argparse.Namespace) -> int:
    """What a run did, from its own record. Reads only."""
    from . import paths as paths_mod
    from .workbench import review as review_mod

    found = review_mod.load(Path(paths_mod.workbench_db()), args.run_id or "")
    if found is None:
        print(f"[faraday] review: {'no run called ' + args.run_id if args.run_id else 'there are no runs yet'}", file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2) if args.json else review_mod.text(found))
    return 0


def cmd_rollback(cfg: dict, args: argparse.Namespace) -> int:
    """List checkpointed runs, or undo one run's approved writes in a workspace."""
    from . import paths as paths_mod
    from .workbench.checkpoint import CheckpointError, CheckpointStore

    root = paths_mod.home() / "rollback"
    store = CheckpointStore(root)
    try:
        if args.action == "list":
            if args.run_id is None:
                runs = []
                if root.is_dir():
                    for run_dir in root.iterdir():
                        if not run_dir.is_dir():
                            continue
                        steps = store.steps(run_dir.name)
                        if steps:
                            runs.append(
                                {
                                    "run_id": run_dir.name,
                                    "steps": len(steps),
                                    "newest": max(step["at"] for step in steps),
                                }
                            )
                runs.sort(key=lambda run: run["newest"], reverse=True)
                print(json.dumps({"runs": runs}, indent=2))
                return 0
            steps = store.steps(args.run_id)
            if not (root / args.run_id).is_dir() or not steps:
                print(f"[faraday] rollback: unknown run id: {args.run_id}", file=sys.stderr)
                return 2
            print(json.dumps({"run_id": args.run_id, "steps": steps}, indent=2))
            return 0

        if not args.run_id:
            print("[faraday] rollback restore needs a run id", file=sys.stderr)
            return 2
        if not (root / args.run_id).is_dir() or not store.steps(args.run_id):
            print(f"[faraday] rollback: unknown run id: {args.run_id}", file=sys.stderr)
            return 2
        if args.workspace is not None:
            workspace = Path(args.workspace).expanduser()
        else:  # the directory the run was in, if it recorded one; otherwise here
            workspace = store.workspace_of(args.run_id) or Path(".")
        if not workspace.is_dir():
            print(f"[faraday] rollback: workspace is not a directory: {workspace}", file=sys.stderr)
            return 2
        result = store.restore(args.run_id, workspace, step=args.step, force=args.force)
        print(json.dumps(result, indent=2))
        if result["refused"]:
            print(
                f"[faraday] rollback: {len(result['refused'])} file(s) refused; "
                "pass --force to override",
                file=sys.stderr,
            )
            return 1
        return 0
    except CheckpointError as exc:
        print(f"[faraday] rollback: {exc}", file=sys.stderr)
        return 2


def _split_targets(values: list[str] | None) -> list[str]:
    """Flatten repeated/comma-separated `--export` values, keeping order, dropping repeats."""
    names: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part and part not in names:
                names.append(part)
    return names


def _print_rows(rows: list[dict]) -> None:
    for row in rows:
        detail = f" ({row['error']})" if row.get("error") else ""
        print(f"{row['target']}: {row['state']} {row['path']}{detail}")


def _any_drift(rows: list[dict]) -> bool:
    return any(row["state"] in ("stale", "missing", "refused") for row in rows)


def _planned_state(current: str, path: Path) -> str:
    """What a write would do, from a `check` result."""
    if current == "ok":
        return "unchanged"
    return "updated" if path.exists() else "created"


def _memory_export(cfg: dict, args: argparse.Namespace) -> int:
    from . import memory_export as export_mod

    known = export_mod.targets(cfg)
    names = _split_targets(args.export)
    if not names and args.check:
        configured = config_mod.get(cfg, "memory", "export_targets", default=[]) or []
        names = _split_targets(
            [configured] if isinstance(configured, str) else [str(n) for n in configured]
        )
        if not names:
            print(
                "[faraday] --check needs --export TARGET or memory.export_targets in config; "
                f"known targets: {', '.join(known)}",
                file=sys.stderr,
            )
            return 2
    unknown = [n for n in names if n not in known]
    if unknown:
        print(
            f"[faraday] unknown memory export target(s): {', '.join(unknown)}; "
            f"known: {', '.join(known)}",
            file=sys.stderr,
        )
        return 2
    block = export_mod.render(cfg)
    dry = bool(args.dry_run and not args.check)
    rows: list[dict] = []
    for name in names:
        path = known[name]
        row: dict = {"target": name, "path": str(path)}
        try:
            if args.check:
                row["state"] = export_mod.check(path, block)
            elif dry:
                hits = export_mod.scan_secrets(block)
                if hits:
                    raise export_mod.ExportError(
                        f"{path}: refused, block matches secret pattern(s) {', '.join(hits)}"
                    )
                row["state"] = _planned_state(export_mod.check(path, block), path)
                row["dry_run"] = True
            else:
                row.update(export_mod.apply(path, block))
        except export_mod.ExportError as exc:
            row["state"] = "refused"
            row["error"] = str(exc)
        rows.append(row)
    bad = _any_drift(rows)
    if args.json:
        payload: dict = {"ok": not bad, "targets": rows}
        if dry:
            payload["block"] = block
        print(json.dumps(payload, indent=2))
    else:
        if dry:
            print(block)
        _print_rows(rows)
    return 1 if bad else 0


def cmd_connect(cfg: dict, args: argparse.Namespace) -> int:
    from . import connect_export as export_mod

    known = export_mod.TARGETS
    names = _split_targets(args.export)
    unknown = [n for n in names if n not in known]
    if unknown:
        print(
            f"[faraday] unknown connect target(s): {', '.join(unknown)}; "
            f"known: {', '.join(known)} (codex is unverified and never written)",
            file=sys.stderr,
        )
        return 2
    try:
        servers = export_mod.shareable(cfg=cfg)
    except export_mod.ExportError as exc:
        print(f"[faraday] connect: {exc}", file=sys.stderr)
        return 1
    home = Path.home()
    repo = Path(config_mod.REPO_ROOT)
    listing = not names and not args.check
    writing = bool(names) and not args.check and not args.dry_run
    rows: list[dict] = []
    for name in names or list(known):
        target = known[name]
        path = target.path(home, repo)
        if args.check and not names and not export_mod.in_use(target, path):
            continue
        row: dict = {"target": name, "path": str(path)}
        try:
            if writing:
                row.update(export_mod.apply(target, path, servers))
            else:
                state = export_mod.check(target, path, servers)
                if names and args.dry_run and not args.check:
                    state = _planned_state(state, path)
                    row["dry_run"] = True
                row["state"] = state
        except export_mod.ExportError as exc:
            row["state"] = "refused"
            row["error"] = str(exc)
        rows.append(row)
    if listing:
        rows.append(
            {"target": "codex", "path": str(home / ".codex" / "config.toml"), "state": "unverified"}
        )
    bad = _any_drift(rows)
    if args.json:
        print(
            json.dumps(
                {"ok": not bad, "servers": [s.id for s in servers], "targets": rows}, indent=2
            )
        )
    else:
        if listing:
            print("shareable servers: " + (", ".join(s.id for s in servers) or "none"))
        _print_rows(rows)
    return 0 if listing else (1 if bad else 0)


def cmd_memory(cfg: dict, args: argparse.Namespace) -> int:
    if args.export or args.check:
        return _memory_export(cfg, args)
    db = knowledge_mod.database_path()
    try:
        if args.forget:
            with knowledge_mod.Knowledge(db) as knowledge:
                deleted = knowledge.forget_entity(args.forget)
            print(json.dumps({"ok": deleted, "entity_id": args.forget}, indent=2))
            return 0 if deleted else 1
        if args.merge:
            parts = args.merge.split()
            if len(parts) != 2:
                print(
                    f'[faraday] --merge takes "FROM TO", e.g. "{knowledge_mod.EXAMPLE_MERGE}"',
                    file=sys.stderr,
                )
                return 2
            with knowledge_mod.Knowledge(db) as knowledge:
                result = knowledge.merge_entities(*parts)
            print(json.dumps(result, indent=2))
            return 0
        if args.entity:
            metadata = None
            if args.metadata:
                try:
                    metadata = json.loads(args.metadata)
                except json.JSONDecodeError as exc:
                    print(f"[faraday] --metadata is not JSON: {exc}", file=sys.stderr)
                    return 2
                if not isinstance(metadata, dict):
                    print("[faraday] --metadata must be a JSON object", file=sys.stderr)
                    return 2
            with knowledge_mod.Knowledge(db) as knowledge:
                result = knowledge.upsert_entity(
                    args.entity, label=args.label, metadata=metadata
                )
            print(json.dumps(result, indent=2))
            return 0
        if args.link:
            parts = args.link.split()
            if len(parts) != 3:
                print(
                    '[faraday] --link takes "FROM RELATION TO", e.g. '
                    f'"{knowledge_mod.EXAMPLE_RELATION}"',
                    file=sys.stderr,
                )
                return 2
            with knowledge_mod.Knowledge(db) as knowledge:
                result = knowledge.link(*parts)
            print(json.dumps(result, indent=2))
            return 0
        if args.links:
            with knowledge_mod.Knowledge(db) as knowledge:
                rows = knowledge.links(args.links, limit=args.limit)
            print(json.dumps(rows, indent=2))
            return 0
        if args.search:
            with knowledge_mod.Knowledge(db) as knowledge:
                rows = knowledge.search_documents(
                    args.search, persona=args.persona, limit=args.limit
                )
            print(json.dumps(rows, indent=2))
            return 0
        if args.rules:
            with knowledge_mod.Knowledge(db) as knowledge:
                rows = knowledge.search_rules(args.rules, limit=args.limit)
            print(json.dumps(rows, indent=2))
            return 0
        if args.init:
            stats = knowledge_mod.ensure_schema(db)
        else:
            with knowledge_mod.Knowledge(db) as knowledge:
                stats = knowledge.stats()
    except knowledge_mod.KnowledgeError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(stats, indent=2))
    if not stats.get("vector_enabled"):
        print(
            "[faraday] sqlite-vec is not loaded: keyword search works, vector search will refuse",
            file=sys.stderr,
        )
    return 0


def _confirm_installers(pending: list[tuple[str, list[str]]]) -> bool:
    """Show the installer commands and ask. Without a terminal the answer is no, never a guess."""
    print("These commands will run on this machine:", file=sys.stderr)
    for name, argv in pending:
        print(f"  {name}: {' '.join(argv)}", file=sys.stderr)
    if not sys.stdin.isatty():
        print("[faraday] refusing to run installers without a terminal; pass --yes to run them", file=sys.stderr)
        return False
    try:
        return input("Run them? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def cmd_offload(cfg: dict, args: argparse.Namespace) -> int:
    if args.scoreboard:
        print(json.dumps(offload_mod.scoreboard(cfg, days=args.days), indent=2))
        return 0
    if args.doctor:
        try:
            report = offload_mod.doctor(cfg)
        except offload_mod.OffloadError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2))
        return 0

    if args.install_missing:
        try:
            report = offload_mod.install_missing(
                cfg, dry_run=args.dry_run, confirm=None if args.yes else _confirm_installers
            )
        except offload_mod.OffloadError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2))
        failed = [entry for entry in report if entry.get("ran") and not entry.get("ok")]
        declined = any(entry.get("declined") for entry in report)
        return 1 if failed or declined else 0

    prompt = args.prompt
    if args.prompt_file:
        try:
            prompt = Path(args.prompt_file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[faraday] cannot read prompt file: {exc}", file=sys.stderr)
            return 1
    if not args.provider or not prompt:
        print(
            "[faraday] offload needs --provider and --prompt or --prompt-file (see --doctor)",
            file=sys.stderr,
        )
        return 2

    lowered = args.provider.strip().lower()
    if args.parallel or lowered in ("parallel", "fanout", "race", "gather"):
        only = [part.strip() for part in (args.providers or "").split(",") if part.strip()] or None
        fan = offload_mod.run_parallel(
            cfg,
            prompt,
            only=only,
            strategy=args.strategy,
            cwd=args.cwd,
            timeout_s=args.timeout,
            dry_run=args.dry_run,
        )
        printable = {key: value for key, value in fan.items() if key != "outcomes"}
        print(json.dumps(printable, indent=2))
        for outcome in fan.get("outcomes", []):
            print(f"--- {outcome.get('provider')} ({outcome.get('reason')})")
            if outcome.get("stdout"):
                print(outcome["stdout"])
        return 0 if fan["ok"] else 1

    def stop(_signal: int, _frame: object) -> None:
        raise SystemExit(143)  # so the helper is stopped too, instead of writing on alone

    with contextlib.suppress(ValueError):  # not the main thread
        signal.signal(signal.SIGTERM, stop)
    result = offload_mod.run(
        cfg,
        args.provider,
        prompt,
        cwd=args.cwd,
        timeout_s=args.timeout,
        dry_run=args.dry_run,
    )
    printable = {key: value for key, value in result.items() if key not in ("stdout", "stderr")}
    print(json.dumps(printable, indent=2))
    if result.get("stdout"):
        print(result["stdout"])
    if result.get("stderr"):
        print(result["stderr"], file=sys.stderr)
    return 0 if result["ok"] else 1


def cmd_telegram(cfg: dict, args: argparse.Namespace) -> int:
    from . import gateway as gateway_mod

    if args.action == "serve":
        return gateway_mod.serve(
            cfg,
            dry_run=args.dry_run,
            once=args.once,
            interval=args.interval,
            timeout_s=args.timeout,
            limit=args.limit,
        )
    print(json.dumps(gateway_mod.status(cfg), indent=2))
    return 0


def cmd_needs_owner(cfg: dict, args: argparse.Namespace) -> int:
    if args.resolve:
        result = needs_owner_mod.resolve(cfg, args.resolve)
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    if args.notify:
        result = needs_owner_mod.notify_pending(cfg)
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    items = needs_owner_mod.open_items(cfg)
    print(json.dumps({"ok": True, "count": len(items), "items": items}, indent=2))
    return 0


class FaradayParser(argparse.ArgumentParser):
    """argparse with the same colour policy everywhere help is printed."""

    def parse_args(self, args=None, namespace=None):
        values = list(sys.argv[1:] if args is None else args)
        if "improve" in values:
            position = values.index("improve")
            if position + 2 < len(values):
                action = values[position + 1]
                cursor = position + 2
                while (
                    action in {"show", "decline", "never", "apply", "undo"}
                    and cursor < len(values)
                ):
                    candidate = values[cursor]
                    if candidate in {
                        "--json",
                        "--dry-run",
                        "-q",
                        "--quiet",
                        "-v",
                        "--verbose",
                    }:
                        cursor += 1
                        continue
                    if candidate == "--project":
                        cursor += 2
                        continue
                    if candidate.startswith("--project="):
                        cursor += 1
                        continue
                    if (
                        candidate.startswith("-")
                        and candidate != "--"
                        and not candidate.startswith("--id=")
                    ):
                        values[cursor] = f"--id={candidate}"
                    break
        parsed = super().parse_args(values, namespace)
        option_id = getattr(parsed, "id_option", None)
        if option_id is not None:
            parsed.id = option_id
        return parsed

    def format_help(self) -> str:
        return color_mod.help_text(super().format_help())


def _add_global_flags(
    parser: argparse.ArgumentParser, *, top_level: bool = False
) -> None:
    """Wire the verbosity contract into a top-level or subcommand parser.

    Subcommands suppress the defaults so a flag given before the subcommand
    survives the second parse. `-q`/`-v` are free on every command today.
    """
    default = False if top_level else argparse.SUPPRESS
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        default=default,
        help="suppress informational notices on stderr; results and errors still print",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=default,
        help="print diagnostic detail on stderr; stdout is unchanged",
    )


def _add_color_flags(
    parser: argparse.ArgumentParser,
    *,
    top_level: bool = False,
    flag: str = "--color",
) -> None:
    """Wire the colour contract into a top-level or subcommand parser.

    A command in `color_mod.OWN_COLOR_COMMANDS` owns `--color` for its own
    argument, so its mode flag is `--color-mode`; every other command uses
    `--color`. Subcommands suppress
    the defaults so either position survives the parse without clobbering the
    other.
    """
    parser.add_argument(
        flag,
        choices=list(color_mod.CHOICES),
        default=None if top_level else argparse.SUPPRESS,
        help="ANSI colour: auto (default), always or never; --no-color is the alias for never",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        default=False if top_level else argparse.SUPPRESS,
        help="never write ANSI colour (same as --color=never; also honours NO_COLOR)",
    )


def _subparser_action(
    parser: argparse.ArgumentParser,
) -> argparse._SubParsersAction | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


_COMMAND_ORDER = [
    "site",
    "check",
    "bootcheck",
    "ok",
    "supervise",
    "notify-test",
    "brief",
    "backup",
    "agents",
    "refresh",
    "retention",
    "reflect",
    "memory",
    "connect",
    "offload",
    "needs-owner",
    "telegram",
    "queue",
    "autonomy",
    "self-build",
    "nightshift",
    "mission",
    "daemon",
    "goals",
    "improve",
    "google",
    "cadence",
    "node",
    "connectors",
    "market",
    "skills",
    "sprint",
    "watch",
    "watchman",
    "pulse",
    "benchmark",
    "probe",
    "desktop",
    "dashboard",
    "workbench",
    "app",
    "control",
    "eye",
    "doctor",
    "init",
    "plugins",
    "ext",
    "acp",
    "run",
    "repl",
    "units",
    "auth",
    "weekly",
    "drive",
    "actions",
    "completion",
    "version",
    "help",
]


def _restore_command_order(sub: argparse._SubParsersAction) -> None:
    """Keep the historic help order when the shop parsers register later."""
    order = list(_COMMAND_ORDER)
    for name, after in getattr(_shop_cli, "ORDER_AFTER", {}).items():
        order.insert(order.index(after) + 1 if after in order else len(order), name)
    order = [name for name in order if name in sub.choices]
    if len(order) != len(sub.choices):
        return
    choices = {name: sub.choices[name] for name in order}
    sub.choices.clear()
    sub.choices.update(choices)
    helps: dict[str, argparse.Action] = {}
    for action in sub._choices_actions:
        helps.setdefault(action.dest, action)
    sub._choices_actions[:] = [helps[name] for name in order if name in helps]


# Commands backed by a module this build may not include (the public export leaves out the
# unattended-build modules). Hiding them keeps help and completion honest.
_OPTIONAL_COMMANDS = {
    "self-build": "self_build",
    "nightshift": "self_build",
    "mission": "conductor",
    "drive": "drive",
}


def unshipped_commands() -> set[str]:
    """Commands whose backing module is not part of this build."""
    import importlib.util

    return {
        command
        for command, module in _OPTIONAL_COMMANDS.items()
        if importlib.util.find_spec(f"{__package__}.{module}") is None
    }


def _drop_unshipped_commands(sub: argparse._SubParsersAction) -> None:
    for command in unshipped_commands():
        sub.choices.pop(command, None)
        sub._choices_actions = [a for a in sub._choices_actions if a.dest != command]


def add_health_parser(sub: argparse._SubParsersAction) -> None:
    ok = sub.add_parser("ok", help="after a restart: check everything, fix what it can, say what is left")
    ok.add_argument("--campaign", action="store_true", help="also start the validation campaign loop if all is good")
    ok.add_argument("--json", action="store_true", help="the result as JSON")

    bootcheck = sub.add_parser("bootcheck", help="after a restart: confirm every service is running")
    bootcheck.add_argument("--wait-s", type=float, default=240.0, help="how long to let slow services come up first")
    bootcheck.add_argument("--no-restart", action="store_true", help="report only; restart nothing")
    bootcheck.add_argument("--json", action="store_true", help="the report as JSON")

    check = sub.add_parser("check", help="run one health sweep")
    check.add_argument("--json", action="store_true", help="the sweep as JSON")

    supervise = sub.add_parser("supervise", help="watch the site process")
    supervise.add_argument("--once", action="store_true", help="single tick, for a systemd timer")


    notify_test = sub.add_parser("notify-test", help="send a test Telegram message")
    notify_test.add_argument("--json", action="store_true", help="the probe result as JSON")

    brief = sub.add_parser("brief", help="compose the persona digest")
    brief.add_argument("--persona", default="nebula", choices=["nebula", "buddy"])
    brief.add_argument("--send", action="store_true", help="also send it to Telegram")
    brief.add_argument("--json", action="store_true", help="persona, text and send status as JSON")


def add_store_parser(sub: argparse._SubParsersAction) -> None:
    backup = sub.add_parser(
        "backup", help="snapshot the knowledge database or the full Faraday state"
    )
    backup.add_argument("--keep", type=int, default=7, help="snapshots to retain")
    backup.add_argument(
        "--path", default=None, help="database to snapshot (default: the resolved knowledge.db)"
    )
    backup.add_argument(
        "--state",
        action="store_true",
        help="snapshot databases, journals and config into the data backups directory",
    )
    backup.add_argument(
        "--verify",
        nargs="?",
        const="latest",
        default=None,
        metavar="PATH",
        help="verify a state snapshot (default: the latest one)",
    )
    backup.add_argument(
        "--drill",
        nargs="?",
        const="latest",
        default=None,
        metavar="PATH",
        help=(
            "restore a state snapshot into a temp dir and prove its databases, "
            "sessions, declarations and goals read back (default: the latest one)"
        ),
    )


    agents = sub.add_parser("agents", help="the agent roster, its tasks and its contracts")
    agents.add_argument("--show", metavar="AGENT", default=None, help="one agent in full")
    agents.add_argument(
        "--brief", metavar="AGENT:TASK", default=None,
        help="the scoped instruction set Hermes would hand that agent",
    )
    agents.add_argument("--lint", action="store_true", help="fail on any contract disagreement")
    agents.add_argument(
        "--json", action="store_true", help="the roster (with --lint: the report) as JSON"
    )
    agents.add_argument(
        "--install-skills",
        action="store_true",
        help="install the skill files in the layout Hermes scans",
    )
    agents.add_argument(
        "--dest",
        default=None,
        metavar="DIR",
        help="skills destination (default: $HERMES_HOME/skills)",
    )
    agents.add_argument(
        "--run",
        metavar="AGENT:TASK",
        default=None,
        help="run that agent's task on its own model, with its scoped brief",
    )
    agents.add_argument(
        "--request",
        default="",
        help="the original request handed to --run",
    )

    sub.add_parser("refresh", help="daily upkeep: WAL checkpoint, optimize, bounded prune")

    retention = sub.add_parser(
        "retention", help="prune old artifacts by window (dry run unless --apply)"
    )
    retention.add_argument(
        "--apply", action="store_true", help="actually delete; the default reports only"
    )

    reflect = sub.add_parser("reflect", help="weekly self-audit: failures into preventative rules")
    reflect.add_argument(
        "--dry-run", action="store_true", help="print the prompt and write nothing"
    )
    reflect.add_argument(
        "--since-hours", type=int, default=168, help="failure window in hours (default 168)"
    )

    memory = sub.add_parser("memory", help="knowledge.db: create the schema, search, report")
    memory.add_argument("--init", action="store_true", help="create or migrate the schema")
    memory.add_argument("--search", metavar="QUERY", default=None, help="search documents")
    memory.add_argument("--rules", metavar="QUERY", default=None, help="search learned rules")
    memory.add_argument("--stats", action="store_true", help="print counts (this is the default)")
    memory.add_argument("--entity", metavar="ID", help=f"register an entity, e.g. {knowledge_mod.EXAMPLE_ENTITY}")
    memory.add_argument("--label", default="", help="label for --entity")
    memory.add_argument(
        "--metadata", default=None, help='JSON object for --entity, e.g. \'{"price_cents": 4500}\''
    )
    memory.add_argument(
        "--link",
        metavar='"FROM RELATION TO"',
        help=f'connect two registered entities, e.g. "{knowledge_mod.EXAMPLE_RELATION}"',
    )
    memory.add_argument("--links", metavar="ID", help="edges touching one entity")
    memory.add_argument("--forget", metavar="ID", help="delete an entity and its edges")
    memory.add_argument(
        "--merge", metavar='"FROM TO"', help="fold a duplicate id into the canonical one"
    )
    memory.add_argument(
        "--export",
        metavar="TARGET[,TARGET]",
        action="append",
        help="write the owner-memory block into agents, claude, claude-home or codex-home",
    )
    memory.add_argument(
        "--check",
        action="store_true",
        help="with --export (or memory.export_targets): report drift, write nothing",
    )
    memory.add_argument(
        "--dry-run", action="store_true", help="with --export: print the block and write nothing"
    )
    memory.add_argument(
        "--json", action="store_true", help="machine-readable --export/--check output"
    )
    memory.add_argument("--persona", default="nebula", choices=["nebula", "buddy"])
    memory.add_argument("--limit", type=int, default=10)


def add_learning_parser(sub: argparse._SubParsersAction) -> None:
    connect = sub.add_parser(
        "connect", help="project shared MCP servers into the other AI tools' configs"
    )
    connect.add_argument(
        "--export",
        metavar="TARGET[,TARGET]",
        action="append",
        help="write faraday-* entries into claude, copilot, opencode, gemini, qwen or antigravity",
    )
    connect.add_argument(
        "--check", action="store_true", help="exit 1 on stale or missing; write nothing"
    )
    connect.add_argument(
        "--dry-run", action="store_true", help="report what --export would do; write nothing"
    )
    connect.add_argument("--json", action="store_true", help="machine-readable output")

    learn = sub.add_parser(
        "learn",
        help="learn how you work from the assistants you have connected",
    )
    learn.add_argument(
        "--list", action="store_true", help="show providers and lockdown status"
    )
    learn.add_argument(
        "--run",
        nargs="*",
        default=None,
        metavar="PROVIDER",
        help="interview one or more providers (default: all installed)",
    )
    learn.add_argument(
        "--runs", action="store_true",
        help="propose facts from your own Faraday run history (counts only; you approve each)",
    )
    learn.add_argument(
        "--forget", default=None, metavar="PROVIDER",
        help="remove a provider's learned facts",
    )

    gpu = sub.add_parser("gpu", help="today's GPU-minute budget: status, extend, reset")
    gpu.add_argument("action", nargs="?", default="status", choices=["status", "extend", "reset"])
    gpu.add_argument("minutes", nargs="?", type=float, default=None, help="minutes to add (extend; default: the configured step)")
    gpu.add_argument("--yes", action="store_true", help="confirm a reset")

    reviewing = sub.add_parser("review", help="what a run did, what changed and what went wrong")
    reviewing.add_argument("run_id", nargs="?", default="", help="the run (default: the latest)")
    reviewing.add_argument("--json", action="store_true")
    rollback = sub.add_parser(
        "rollback", help="list snapshot runs or undo a run's file writes"
    )
    rollback.add_argument("action", choices=["list", "restore"])
    rollback.add_argument("run_id", nargs="?", default=None, help="the run to inspect or undo")
    rollback.add_argument(
        "--step", type=int, default=None, metavar="N", help="restore only steps N and later"
    )
    rollback.add_argument(
        "--force", action="store_true", help="overwrite files changed since the run"
    )
    rollback.add_argument(
        "--workspace", default=None, help="project directory to restore into (default: where the run was)"
    )

    offload = sub.add_parser("offload", help="hand a stuck task to a free CLI agent")
    offload.add_argument(
        "--doctor", action="store_true", help="what is installed, scriptable and used today"
    )
    offload.add_argument(
        "--provider",
        default="auto",
        help="provider name, or auto to walk offload.chain (default: auto)",
    )
    offload.add_argument(
        "--install-missing",
        action="store_true",
        help="provision configured CLIs that are not on PATH, then exit (asks first; --yes skips the question)",
    )
    offload.add_argument(
        "--yes",
        action="store_true",
        help="with --install-missing, run the installer commands without asking",
    )
    offload.add_argument("--prompt", default=None, help="the prompt to send")
    offload.add_argument("--prompt-file", default=None, help="read the prompt from a file")
    offload.add_argument("--cwd", default=None, help="working directory inside offload.cwd_roots")
    offload.add_argument("--timeout", type=float, default=None, help="override the provider timeout")
    offload.add_argument(
        "--parallel",
        action="store_true",
        help="fan one brief out to several free agents at once",
    )
    offload.add_argument(
        "--strategy",
        choices=["race", "gather"],
        default=None,
        help="race: first reply wins; gather: every reply (default: offload.parallel.strategy)",
    )
    offload.add_argument(
        "--providers", default=None, help="comma-separated providers for --parallel (default: offload.chain)"
    )
    offload.add_argument("--dry-run", action="store_true", help="print the argv, run nothing")
    offload.add_argument(
        "--scoreboard", action="store_true", help="per-provider runs, outcomes and latency"
    )
    offload.add_argument("--days", type=int, default=7, help="scoreboard window (default 7)")


def add_worker_parser(sub: argparse._SubParsersAction) -> None:
    needs = sub.add_parser("needs-owner", help="decisions waiting on the owner")
    needs.add_argument("--list", action="store_true", help="open items (the default)")
    needs.add_argument("--resolve", metavar="ID", default=None, help="close one item")
    needs.add_argument("--notify", action="store_true", help="send un-notified items, once")

    telegram = sub.add_parser(
        "telegram", help="the inbound Telegram gateway: status, serve"
    )
    telegram.add_argument(
        "action", nargs="?", default="status", choices=["status", "serve"]
    )
    telegram.add_argument(
        "--dry-run",
        action="store_true",
        help="report the resolved configuration; never call the Telegram API",
    )
    telegram.add_argument("--once", action="store_true", help="one poll, then exit")
    telegram.add_argument(
        "--interval", type=float, default=2.0, help="seconds between polls"
    )
    telegram.add_argument("--timeout", type=int, default=25, help="long-poll seconds")
    telegram.add_argument("--limit", type=int, default=20, help="updates per poll")


    queue = sub.add_parser("queue", help="what needs doing next, ranked")
    queue.add_argument("--tick", action="store_true", help="build the queue and journal one line")
    queue.add_argument("--execute", action="store_true", help="run the analyse and prepare jobs")
    queue.add_argument("--act", action="store_true", help="alias for --execute")

    autonomy = sub.add_parser("autonomy", help="what the worker did (the journal)")
    autonomy.add_argument("--tail", type=int, default=20)

    self_build = sub.add_parser(
        "self-build", help="run one unattended build shift on a reviewable branch"
    )
    self_build.add_argument("--hours", type=float, default=None, help="wall clock for this shift")
    self_build.add_argument("--items", type=int, default=None, help="how many items to attempt")
    self_build.add_argument("--dry-run", action="store_true", help="select items, then stop")
    self_build.add_argument(
        "--no-commit",
        action="store_true",
        help="select and plan into Faraday's data dir; never branch, stage or commit",
    )
    self_build.add_argument("--backlog", action="store_true", help="print the measured backlog")
    self_build.add_argument(
        "--no-preflight", action="store_true", help="skip the baseline gate sweep"
    )
    self_build.add_argument("--root", default=None, help="repository root (default: this checkout)")
    self_build.add_argument("--base", default=None, help="commit or branch the night starts from")

    night = sub.add_parser(
        "nightshift", help="toggle and watch the no-commit self-build planning pass"
    )
    night.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "on", "off", "logs", "report"],
    )
    night.add_argument("--write", action="store_true", help="report: write MORNING.md in the data dir")
    night.add_argument("--follow", action="store_true", help="stream the journal")
    night.add_argument("--lines", type=int, default=80, help="journal lines to show")

    mission = sub.add_parser(
        "mission", help="conduct a bounded Freebuff improvement mission"
    )
    mission.add_argument("--hours", type=float, default=None, help="wall clock for this mission")
    mission.add_argument("--turns", type=int, default=None, help="Freebuff turns to conduct")
    mission.add_argument(
        "--provider", default=None, help="offload provider to conduct (default: config)"
    )
    mission.add_argument("--dry-run", action="store_true", help="show candidates, then stop")
    mission.add_argument("--root", default=None, help="repository root (default: this checkout)")
    mission.add_argument("--base", default=None, help="commit or branch the mission starts from")
    mission.add_argument(
        "--brief",
        default=None,
        help="markdown brief in the repo; replaces the scan's candidate list as the task",
    )


    daemon = sub.add_parser("daemon", help="the scheduler: status, doctor, pause, run")
    daemon.add_argument("--drift", action="store_true", help="compare daemons.json with the units")
    daemon.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "doctor", "pause", "resume", "run"],
    )
    daemon.add_argument("--duration", default="1h", help="pause length: 2h, 30m, 90s")
    daemon.add_argument(
        "--iterations", type=int, default=None, help="run N loops then exit (a test, not a service)"
    )

    goals = sub.add_parser("goals", help="your goals file: check it, measure it, scaffold it")
    goals.add_argument("--check", action="store_true", help="parse and report warnings (the default)")
    goals.add_argument("--status", action="store_true", help="each goal with its measured number")
    goals.add_argument("--scaffold", action="store_true", help="write the example if nothing is there")
    goals.add_argument("--backup", action="store_true", help="copy it into the data dir")

    improve = sub.add_parser("improve", help="scan and review measured improvement opportunities")
    improve.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=[
            "scan",
            "list",
            "show",
            "decline",
            "never",
            "stats",
            "cards",
            "apply",
            "undo",
            "recover",
            "cycle",
            "report",
            "lessons",
            "forget",
        ],
    )
    improve.add_argument("id", nargs="?", default=None, metavar="ID")
    improve.add_argument("--id", dest="id_option", help=argparse.SUPPRESS)
    improve.add_argument("--json", action="store_true", help="print the result as JSON")
    improve.add_argument("--project", default=None, help="limit the scan or list to one project")
    improve.add_argument("--dry-run", action="store_true", help="scan without saving opportunities")
    improve.add_argument(
        "--kind", choices=["nightly", "weekly"], default="nightly",
        help="cadence for cycle or report",
    )


def add_accounts_parser(sub: argparse._SubParsersAction) -> None:
    outbox = sub.add_parser("outbox", help="review and send owner-approved mail drafts")
    outbox_sub = outbox.add_subparsers(dest="outbox_action")
    outbox.set_defaults(outbox_action="list")
    outbox_list = outbox_sub.add_parser("list", help="list drafts")
    outbox_list.add_argument("--json", action="store_true")
    outbox_show = outbox_sub.add_parser("show", help="show every field of a draft")
    outbox_show.add_argument("id")
    outbox_show.add_argument("--json", action="store_true")
    outbox_send = outbox_sub.add_parser("send", help="show and send a draft after typed approval")
    outbox_send.add_argument("id")
    outbox_permissions = outbox_sub.add_parser(
        "permissions", help="show provider mail permissions for a connected account"
    )
    outbox_permissions.add_argument("account")
    outbox_grant = outbox_sub.add_parser(
        "grant", help="sign in to enable one provider mail permission"
    )
    outbox_grant.add_argument("account")
    outbox_grant.add_argument("permission", choices=["read_one", "save_draft", "send"])
    outbox_grant.add_argument("--from", dest="from_address", default="", help="the address this account sends from")
    outbox_grant.add_argument("--client-id", default="", help="Microsoft: an app registration used only for mail")
    outbox_revoke = outbox_sub.add_parser(
        "revoke", help="turn off one provider mail permission"
    )
    outbox_revoke.add_argument("account")
    outbox_revoke.add_argument("permission", choices=["read_one", "save_draft", "send"])
    outbox_read = outbox_sub.add_parser(
        "read-one", help="read one whole message after owner approval"
    )
    outbox_read.add_argument("account")
    outbox_read.add_argument("message_id")
    outbox_delete = outbox_sub.add_parser("delete", help="delete a draft")
    outbox_delete.add_argument("id")
    smtp = outbox_sub.add_parser("add-smtp", help="add an SMTP account using TLS")
    smtp.add_argument("id")
    smtp.add_argument("--host", required=True)
    smtp.add_argument("--from", dest="from_address", required=True)
    smtp.add_argument("--username", default="")
    smtp.add_argument("--port", type=int, choices=[465, 587], default=465)
    smtp.add_argument("--allow-local", action="store_true")
    smtp.add_argument("--enable-send", action="store_true")
    smtp.add_argument("--password-stdin", action="store_true")
    remove_account = outbox_sub.add_parser("remove-account", help="remove an SMTP account")
    remove_account.add_argument("id")

    google = sub.add_parser("google", help="read your Google Calendar, Tasks and unread mail")
    google.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "connect", "disconnect", "brief"],
    )
    google.add_argument("--client", default=None, metavar="FILE", help="installed-app client JSON")
    google.add_argument("--json", action="store_true", help="print the result as JSON")

    accounts_cmd = sub.add_parser("accounts", help="connect read-only calendar, task and mail accounts")
    accounts_cmd.add_argument(
        "action", nargs="?", default="list", choices=["list", "add", "remove", "brief", "presets"]
    )
    accounts_cmd.add_argument("target", nargs="?", metavar="PROVIDER_OR_ID")
    accounts_cmd.add_argument("--label", default=None, help="owner's label, at most 60 characters")
    accounts_cmd.add_argument("--client", default=None, metavar="FILE", help="Google installed-app client JSON")
    accounts_cmd.add_argument("--client-id", default=None, help="Microsoft public client ID")
    accounts_cmd.add_argument("--host", default=None, help="IMAP server host")
    accounts_cmd.add_argument("--port", type=int, default=993, help="IMAP server port")
    accounts_cmd.add_argument("--user", default=None, help="account user name")
    accounts_cmd.add_argument("--password-stdin", action="store_true", help="read password from standard input")
    accounts_cmd.add_argument("--preset", choices=["fastmail", "icloud", "yahoo", "zoho", "aol", "gmx", "proton-bridge"])
    accounts_cmd.add_argument("--trust-fingerprint", default=None, help="confirmed SHA-256 fingerprint for local bridge")
    accounts_cmd.add_argument("--url", action="store_true", help="read the private HTTPS address with a hidden prompt")
    accounts_cmd.add_argument("--url-stdin", action="store_true", help="read the private HTTPS address from standard input")
    accounts_cmd.add_argument("--allow-local", action="store_true", help="allow a private or loopback service address")
    accounts_cmd.add_argument("--json", action="store_true", help="print the result as JSON")


def add_extensions_parser(sub: argparse._SubParsersAction) -> None:
    cadence = sub.add_parser("cadence", help="the autonomous loop: cadence, break, facets")
    cadence.add_argument(
        "action", nargs="?", default="status", choices=["status", "pause", "resume", "focus", "plan"]
    )
    cadence.add_argument("--duration", default="2h", help="pause length: 2h, 30m")
    cadence.add_argument("--facet", default="", help="one business facet to prefer")

    node = sub.add_parser(
        "node",
        help="second machine: token, listen (hub), join/serve (node), list, ping, deploy, sites, stop",
    )
    node.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=["token", "issue", "listen", "join", "serve", "list", "ping", "deploy", "sites", "stop"],
    )
    node.add_argument("--hub", default="", help="hub URL, e.g. http://192.168.1.20:8788")
    node.add_argument(
        "--token",
        default="",
        help="bearer token on argv (discouraged: lands in shell history and ps; "
        "prefer --token-file, FARADAY_NODE_TOKEN or the prompt)",
    )
    node.add_argument("--token-file", default="", help="read the bearer token from this file")
    node.add_argument("--name", default="", help="this node's name, or the site name")
    node.add_argument("--node", default="", help="which registered node to use")
    node.add_argument(
        "--host",
        default="",
        help="listen address for the hub (default 127.0.0.1; pass a tailscale or LAN address to reach a node)",
    )
    node.add_argument("--port", type=int, default=0, help="hub port (default 8788)")
    node.add_argument("--site", default="", help="site directory to deploy")
    node.add_argument("--bind", default="127.0.0.1", help="deploy: address the node's static server binds (default 127.0.0.1; pass 0.0.0.0 to expose the site on your network)")
    node.add_argument("--wait", type=float, default=45.0, help="seconds to wait for the node")
    node.add_argument("--once", action="store_true", help="serve: poll one job and return")
    node.add_argument("--rotate", action="store_true", help="token: replace the current token")

    connectors = sub.add_parser(
        "connectors", help="connect services: list, add, install, enable, disable, remove"
    )
    connectors.add_argument(
        "action", nargs="?", default="list", choices=["list", "install", "add", "remove", "enable", "disable"]
    )
    connectors.add_argument("id", nargs="?", default="", help="connector id or new name")
    connectors.add_argument("--command", dest="command_prog", help="program to run on this computer")
    connectors.add_argument(
        "--arg", dest="connector_args", action="append", default=[], help="one argument (repeatable)"
    )
    connectors.add_argument(
        "--env", dest="connector_env", action="append", default=[], help="environment variable name (repeatable)"
    )
    connectors.add_argument("--summary", default="", help="short description")
    connectors.add_argument(
        "--url",
        help="HTTPS streamable-MCP endpoint (supported by Faraday's MCP client)",
    )

    market = sub.add_parser(
        "market",
        help="skills across your tools: list, found, scan, install, share, status, catalog",
    )
    market.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=[
            "list",
            "found",
            "scan",
            "install",
            "enable",
            "approve",
            "disable",
            "remove",
            "share",
            "unshare",
            "status",
            "catalog",
        ],
    )
    market.add_argument("target", nargs="?", default="", help="a path, or an installed skill name")
    market.add_argument("--to", default="", help="share/unshare: comma-separated tools")
    market.add_argument("--json", action="store_true", help="the result as JSON")

    skills = sub.add_parser("skills", help="procedural skills: list, show, search, import")
    skills.add_argument(
        "action", nargs="?", default="list", choices=["list", "show", "search", "import"]
    )
    skills.add_argument("name", nargs="?", default="")
    skills.add_argument("--query", default="")
    skills.add_argument("--source", default="")
    skills.add_argument("--dest", default="")
    skills.add_argument("--overwrite", action="store_true")


def add_ops_parser(sub: argparse._SubParsersAction) -> None:
    sprint = sub.add_parser("sprint", help="one bounded, leased sprint")
    sprint.add_argument("--next", action="store_true", help="run the top eligible job")
    sprint.add_argument("--dry-run", action="store_true", help="show the candidates, run nothing")
    sprint.add_argument(
        "--job-file", default=None, help="run one job from JSON (the supervised child entry)"
    )
    sprint.add_argument("--result", default=None, help="write the outcome JSON here")

    watch_log = sub.add_parser("watch", help="follow a live helper log")
    watch_log.add_argument("name", nargs="?", default=None, help="provider name to follow")
    watch_log.add_argument("--file", default=None, help="follow this log file directly")
    watch_log.add_argument("--linger", type=int, default=None, help="seconds to wait after the log ends")

    watch = sub.add_parser("watchman", help="the deterministic security sweep")
    watch.add_argument("--dry-run", action="store_true", help="findings only; queue nothing")
    watch.add_argument("--notify", action="store_true", help="send the summary to Telegram")

    pulse = sub.add_parser("pulse", help="the daemon's pulse while working, or its digest")
    pulse.add_argument("--kind", choices=["pulse", "digest"], default=None)
    pulse.add_argument("--send", action="store_true", help="deliver it over Telegram")


    bench = sub.add_parser("benchmark", help="the frozen 10-task benchmark")
    bench.add_argument("--list", action="store_true", help="the frozen task ids and digest")
    bench.add_argument("--run", action="store_true", help="score every task with the roster")
    bench.add_argument("--answers", default=None, help="JSON of id->answer, for an offline score")
    bench.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), default=None)
    bench.add_argument(
        "--agentic",
        action="store_true",
        help="the agent-loop benchmark: real workspaces, the workbench loop, a check per task",
    )
    bench.add_argument("--task", action="append", default=None, help="with --agentic: only this task id")

    probe = sub.add_parser("probe", help="measure one model on this card: load, VRAM, JSON, tools")
    probe.add_argument("--model", required=True, help="an Ollama tag, e.g. gpt-oss-heretic:20b")
    probe.add_argument("--context", type=int, default=32768, help="num_ctx to load at")
    probe.add_argument("--trials", type=int, default=5, help="attempts per JSON schema and tool call")
    probe.add_argument("--think", choices=["on", "off"], default=None, help="reasoning, when the model has it")
    probe.add_argument("--smoke", action="store_true", help="one real turn per roster agent")
    probe.add_argument("--out", default=None, help="directory for the JSON report")
    probe.add_argument("--markdown", action="store_true", help="also print the table a doc can quote")
    probe.add_argument("--timeout", type=float, default=600.0)


def add_desktop_parser(sub: argparse._SubParsersAction) -> None:
    desk = sub.add_parser("desktop", help="see and drive this desktop, inside an owner grant")
    desk.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=[
            "status",
            "windows",
            "grant",
            "revoke",
            "look",
            "click",
            "type",
            "key",
            "focus",
            "scroll",
            "drag",
            "selftest",
        ],
    )
    desk.add_argument("--minutes", type=float, default=10.0, help="grant length")
    desk.add_argument(
        "--reason",
        default=None,
        help="why the grant exists (defaults to 'owner cli grant' if omitted)",
    )
    desk.add_argument("--actor", default="cli", help="who asked; recorded in the grant")
    desk.add_argument(
        "--scope",
        action="append",
        choices=list(desktop_mod.SCOPES),
        default=None,
        help="what the grant may do at all; repeatable (default: unscoped)",
    )
    desk.add_argument(
        "--allow-window",
        action="append",
        default=None,
        metavar="TITLE|id:N",
        help="a window that may receive input, by title/class substring or id; repeatable",
    )
    desk.add_argument("--x", type=int, default=0)
    desk.add_argument("--y", type=int, default=0)
    desk.add_argument("--button", type=int, default=1, help="1 left, 2 middle, 3 right")
    desk.add_argument("--count", type=int, default=1, help="clicks (double click is 2)")
    desk.add_argument("--clicks", type=int, default=3, help="wheel notches; negative is down")
    desk.add_argument("--text", default="", help="text to type")
    desk.add_argument("--combo", default="", help="keysym chord, e.g. ctrl+l")
    desk.add_argument("--window", type=int, default=None, help="window id for focus")
    desk.add_argument("--path", default=None, help="where to save the capture")
    desk.add_argument("--region", default=None, help="capture region x,y,w,h")
    desk.add_argument("--to", type=int, nargs=2, default=None, metavar=("X", "Y"), help="drag end")

    dashboard = sub.add_parser(
        "dashboard",
        help="open the App Dashboard view on loopback (or run the Textual plane with --textual)",
    )
    dashboard.add_argument(
        "--textual",
        action="store_true",
        help="run the Textual control plane instead of the web workbench",
    )
    dashboard.add_argument(
        "--no-open",
        action="store_true",
        help="print the workbench URL without launching a browser",
    )
    dashboard.add_argument(
        "--port", type=int, default=0, help="port for the loopback host (0 picks a free one)"
    )
    dashboard.add_argument(
        "--url",
        default=None,
        help=(
            f"open an existing workbench mount (for example the {config_mod.SITE_LABEL}) "
            "instead of serving this checkout"
        ),
    )
    dashboard.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        default=None,
        metavar="ID",
        help="resume a saved session, or the most recent one when ID is omitted",
    )

    workbench = sub.add_parser(
        "workbench",
        help="retired alias for dashboard (opens the App Dashboard)",
    )
    workbench.add_argument(
        "--no-open",
        action="store_true",
        help="print the workbench URL without launching a browser",
    )
    workbench.add_argument(
        "--port", type=int, default=0, help="port for the loopback host (0 picks a free one)"
    )

    app = sub.add_parser("app", help="serve and open the App in a browser window")
    app.add_argument("--no-open", action="store_true", help="print the App URL without opening it")
    app.add_argument(
        "--port", type=int, default=0, help="port for the loopback host (0 picks a free one)"
    )
    app.add_argument(
        "--project",
        default=None,
        help="open this project directory inside the App (also `faraday <dir>`)",
    )
    app.add_argument(
        "--no-control",
        action="store_true",
        help="do not start an embedded control server when none is running",
    )
    app.add_argument(
        "--live",
        action="store_true",
        help="open Faraday Live voice/camera mode (live.html) instead of the full workbench",
    )
    app.add_argument(
        "--node",
        action="store_true",
        help="open Faraday Live directly in full-screen ambient Node mode (live.html?node=1)",
    )

    control = sub.add_parser("control", help="the local browser control API over a Unix socket")
    control.add_argument(
        "--install", action="store_true", help="add/refresh the faraday-control.service unit"
    )
    control.add_argument(
        "--dry-run", action="store_true", help="with --install, render without writing or starting"
    )
    control.add_argument("--socket", default=None, help="override the Unix socket path")
    control.add_argument("--token-file", default=None, help="override the bearer token path")

    eye = sub.add_parser("eye", help="draw Faraday's living Nebula (the eye); --doctor says what works here")
    eye_run.add_arguments(eye)

    site_cmd = sub.add_parser(
        "site", help="websites Faraday builds, hosts and watches (each with a health dashboard)"
    )
    site_sub = site_cmd.add_subparsers(dest="site_action", required=True)
    site_new = site_sub.add_parser("new", help="scaffold a site with /api/health and dashboard.html")
    site_new.add_argument("name", help="the site's name, e.g. \"Cactus Cards\"")
    site_new.add_argument("--dir", default=None, help="where to create it (default: ~/Sites/<slug>)")
    site_new.add_argument("--port", type=int, default=None, help="loopback port (default: next free from 8200)")
    site_new.add_argument("--no-register", action="store_true", help="do not add it to the health sweep")
    site_list = site_sub.add_parser("list", help="the registered sites")
    site_list.add_argument("--json", action="store_true")
    site_rm = site_sub.add_parser("remove", help="stop watching a site (files are kept)")
    site_rm.add_argument("slug")


def add_setup_parser(sub: argparse._SubParsersAction) -> None:
    models = sub.add_parser("models", help="which local models fit this machine, and what needs a hosted model")
    models_sub = models.add_subparsers(dest="models_action", required=True, metavar="ACTION")
    suggest = models_sub.add_parser("suggest", help="read this machine's hardware and recommend a local model per role")
    suggest.add_argument("--json", action="store_true", help="machine-readable output")
    suggest.add_argument("--context", type=int, default=32768, help="context tokens to plan for (default 32768)")
    models_sub.add_parser("catalog", help="every model the advisor knows, with its evidence")
    sub.add_parser("doctor", help="what this machine has and lacks for Faraday; exits 1 only if something required is missing")
    init = sub.add_parser("init", help="guided first-run setup: experience level, engine, spend cap and sandbox check")
    init.add_argument(
        "--experience",
        choices=["never_coded", "know_a_little", "developer"],
        default=None,
        help="how much coding experience to assume (skips the question)",
    )
    init.add_argument(
        "--engine",
        choices=["local", "hosted", "cloud"],
        default=None,
        help="where models run (skips the question)",
    )
    init.add_argument(
        "--non-interactive",
        action="store_true",
        help="take defaults instead of asking questions",
    )
    init.add_argument("--json", action="store_true", help="machine-readable output")
    sub.add_parser("plugins", help="installed plugins: what loaded, what failed and why")
    ext = sub.add_parser("ext", help="run a command a plugin provides")
    ext.add_argument("ext_command", help="the plugin command name")
    ext.add_argument("ext_args", nargs=argparse.REMAINDER)

    acp = sub.add_parser(
        "acp",
        help=(
            "Agent Client Protocol over stdio: an editor drives a run, or --ask sends "
            "the prompt to that outside AI tool"
        ),
        description=(
            "With no arguments this is the ACP server an editor drives. --ask sends "
            "the prompt to that outside AI tool and prints the reply. Faraday refuses every "
            "permission the tool asks for, but the tool is not sandboxed: what it does "
            "without asking is up to its own settings."
        ),
    )
    acp.add_argument(
        "--ask",
        metavar="AGENT",
        default=None,
        help="send PROMPT to this outside AI tool over ACP (antigravity, opencode, copilot, hermes)",
    )
    acp.add_argument("--cwd", default=".", help="directory the outside tool works in (default: here)")
    acp.add_argument("--json", action="store_true", help="print the reply as JSON")
    acp.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for the reply")
    acp.add_argument("prompt", nargs="?", default=None, help="the prompt to send with --ask")

    run = sub.add_parser(
        "run",
        help="one workbench agent run (tools, sandbox, approvals) without the console",
    )
    run.add_argument("prompt", help="the task, or - to read it from stdin")
    run.add_argument("--workspace", default=".", help="project directory (default: here)")
    run.add_argument("--agent", default="builder")
    run.add_argument(
        "--approve",
        choices=["none", "sandboxed", "readonly"],
        default="sandboxed",
        help=(
            "sandboxed grants every non-network approval (needs bubblewrap); none grants "
            "nothing; readonly declines every approval so the run can only read and answer"
        ),
    )
    run.add_argument("--mode", choices=["build", "plan"], default="build", help="plan is read-only")
    run.add_argument("--format", dest="run_format", choices=["text", "json", "jsonl"], default="text")
    run.add_argument("--timeout", type=float, default=1800.0)
    run.add_argument(
        "--until", default="", metavar="COMMAND",
        help="keep going until this command passes (run in the sandbox, six times at most), e.g. --until 'pytest -q'",
    )
    run.add_argument(
        "--max-steps",
        type=_max_steps_type,
        default=None,
        metavar="N",
        help=(
            "maximum agent steps for the run (1-400; default: use the configured "
            "value, or 60 if none is set)"
        ),
    )

    repl = sub.add_parser("repl", help="the interactive terminal screen")
    repl.add_argument("--exec", dest="exec_line", default=None, help="run one line and exit")
    repl.add_argument(
        "-p",
        "--print",
        dest="print_prompt",
        default=None,
        metavar="PROMPT",
        help=(
            "one provider turn with no tools, printed (same as --exec); `-` reads "
            "the prompt from stdin. For the agent loop use `faraday run`"
        ),
    )
    repl.add_argument(
        "--format",
        dest="exec_format",
        choices=("text", "json", "stream"),
        default="text",
        help=(
            "with --exec/-p: text (the answer), json (one object) or stream "
            "(JSON lines: one per chunk, then a final object)"
        ),
    )
    repl.add_argument("--provider", default="", help="pin the route")
    repl.add_argument(
        "--mode",
        choices=("plan", "build"),
        default=None,
        help="start in plan (read-only) or build mode; resuming keeps the saved mode",
    )
    repl.add_argument(
        "--perms",
        choices=("smart", "manual", "yolo"),
        default=None,
        help="start with these approval tiers; resuming keeps the saved tiers",
    )
    repl.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="RULE",
        help=(
            "let a matching target skip the ask; repeatable, `kind:substring` "
            "(kind is read, write, shell or network) or a bare substring"
        ),
    )
    repl.add_argument(
        "--deny",
        action="append",
        default=[],
        metavar="RULE",
        help=(
            "refuse a matching target before any tier; repeatable, same shape "
            "as --allow, and checked first"
        ),
    )
    repl.add_argument("--cwd", default=None)
    pick = repl.add_mutually_exclusive_group()
    pick.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        default=None,
        metavar="ID",
        help="resume a saved session, or the most recent one when ID is omitted",
    )
    pick.add_argument(
        "--fork",
        nargs="?",
        const="latest",
        default=None,
        metavar="ID",
        help=(
            "start a new session from a copy of this one's transcript, mode and "
            "allow/deny rules, then continue it; the source is left untouched"
        ),
    )
    repl.add_argument(
        "--no-tui",
        action="store_true",
        help="use the line prompt instead of the full-screen harness",
    )
    repl.add_argument(
        "--backdrop",
        choices=("off", "nebula", "buddy", "vesper", "bare"),
        default=None,
        help=(
            "art under the console: off, nebula, buddy, vesper or bare "
            "(default: the stored workbench preference; Ctrl+N cycles)"
        ),
    )
    repl.add_argument(
        "--transparent",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "paint no background, so a translucent terminal profile shows the "
            "desktop through the console (default: on; --no-transparent keeps "
            "the console's own dark background)"
        ),
    )


def add_system_parser(sub: argparse._SubParsersAction) -> None:
    unit = sub.add_parser("units", help="render daemons.json into systemd --user units")
    unit.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=["list", "drift", "apply", "seed", "upsert", "sync-site"],
    )
    unit.add_argument("--dry-run", action="store_true", help="write files but run no systemctl")
    unit.add_argument(
        "--files-only",
        action="store_true",
        help="drift: compare rendered files only; do not ask systemd or check shipped units",
    )
    unit.add_argument(
        "--apply",
        action="store_true",
        help="sync-site: write daemons.json and reconcile the unit (default is a dry run)",
    )
    unit.add_argument("--force", action="store_true", help="replace an existing daemons.json on seed")
    unit.add_argument(
        "--reconcile",
        action="store_true",
        help="start/enable declared units even when no unit file changed",
    )
    unit.add_argument("--file", default=None, help="a daemon JSON object for upsert")

    auth = sub.add_parser("auth", help="provider credential watchdog")
    auth.add_argument("--status", action="store_true", help="probe without alerting")
    auth.add_argument("--notify", action="store_true", help="send one alert per state crossing")


    weekly = sub.add_parser(
        "weekly", help="the once-a-week heavy pass; read-only unless --live"
    )
    weekly.add_argument("--status", action="store_true", help="report the window and baseline only")
    weekly.add_argument("--dry-run", action="store_true", help="inspect the plan without taking the card")
    weekly.add_argument("--force", action="store_true", help="ignore the seven-day window (with --live)")
    weekly.add_argument("--live", action="store_true", help="take the lease and run the frozen benchmark")


    drv = sub.add_parser("drive", help="supervised desktop driving inside an owner grant")
    drv.add_argument(
        "action", nargs="?", default="status", choices=["status", "begin", "stop", "clear"]
    )
    drv.add_argument("--goal", default="")
    drv.add_argument("--minutes", type=float, default=None)
    drv.add_argument("--steps", type=int, default=None)
    drv.add_argument("--reason", default="")

    acts = sub.add_parser("actions", help="DESKTOP_ACTIONS.md playbooks")
    acts.add_argument("name", nargs="?", default=None)
    acts.add_argument("--cwd", default=None)

    completion = sub.add_parser(
        "completion", help="print a shell completion script for bash, zsh or fish"
    )
    completion.add_argument(
        "shell", choices=list(completion_mod.SHELLS), help="shell to generate for"
    )

    sub.add_parser("version", help="print the faraday version")

    help_cmd = sub.add_parser("help", help="show help for a command, like git help")
    help_cmd.add_argument(
        "command_path",
        nargs="*",
        metavar="COMMAND",
        help="command path; omit for the top-level help",
    )


def add_plan_parser(sub: argparse._SubParsersAction) -> None:
    """Register the plan subcommand."""
    plan = sub.add_parser("plan", help="run a plan file task by task")
    plan_sub = plan.add_subparsers(dest="plan_action", required=True, metavar="ACTION")
    run = plan_sub.add_parser("run", help="run each task of a plan through the headless run, committing per task")
    run.add_argument("plan", help="the plan file (## A1. title or ### Task 1: title headings)")
    run.add_argument("--workspace", required=True, help="the project folder to work in")
    run.add_argument("--until", default="", metavar="COMMAND", help="keep going until this command passes, for every task")
    run.add_argument("--tries", type=_tries_type, default=3, help="tries per task before the plan stops (default 3)")


def build_parser() -> argparse.ArgumentParser:
    parser = FaradayParser(prog="faraday_ops", description="Faraday operator duties")
    _add_global_flags(parser, top_level=True)
    parser.add_argument("--config", default=None, help="path to config/config.yaml")
    _add_color_flags(parser, top_level=True)
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"faraday {__version__}",
        help="print the faraday version and exit",
    )
    sub = parser.add_subparsers(dest="command")

    add_health_parser(sub)
    add_store_parser(sub)
    add_learning_parser(sub)
    add_worker_parser(sub)
    add_accounts_parser(sub)
    add_extensions_parser(sub)
    add_ops_parser(sub)
    add_desktop_parser(sub)
    add_setup_parser(sub)
    add_system_parser(sub)
    add_plan_parser(sub)

    # One wiring pass, not a per-command copy: every registered command accepts
    # the verbosity flags and its colour flags after its own name as well as
    # before it. A command that keeps `--color` for its own argument takes
    # `--color-mode` for the process colour policy.
    if _shop_cli is not None:
        _shop_cli.register(sub, _COMMANDS)
    _restore_command_order(sub)

    def wire(name: str, child: argparse.ArgumentParser) -> None:
        _add_global_flags(child)
        _add_color_flags(
            child, flag="--color-mode" if name in color_mod.OWN_COLOR_COMMANDS else "--color"
        )
        # Nested commands (`site new`, `memory ...`) are commands too: the README
        # promises -q/-v after any command's name, and only the first level worked.
        for action in child._actions:
            if isinstance(action, argparse._SubParsersAction):
                for nested_name, nested in action.choices.items():
                    wire(nested_name, nested)

    _drop_unshipped_commands(sub)
    for name, child in sub.choices.items():
        wire(name, child)
    return parser


def cmd_help(cfg: dict, args: argparse.Namespace) -> int:
    """Print the same bytes `<command> --help` prints, from the same parser."""
    parser = build_parser()
    target: argparse.ArgumentParser = parser
    names = [str(name) for name in (getattr(args, "command_path", None) or [])]
    for index, name in enumerate(names):
        action = _subparser_action(target)
        if action is None or name not in action.choices:
            bad = " ".join(names[: index + 1])
            print(
                f"[faraday] unknown command {bad!r}; run 'faraday --help' to list commands",
                file=sys.stderr,
            )
            return 2
        target = action.choices[name]
    sys.stdout.write(target.format_help())
    return 0


def cmd_version(cfg: dict, args: argparse.Namespace) -> int:
    """One line, no config, no chatter: the version the package declares."""
    print(f"faraday {__version__}")
    return 0


def cmd_completion(cfg: dict, args: argparse.Namespace) -> int:
    """The script is the whole output: a redirect is the install step."""
    print(completion_mod.render(args.shell, build_parser()), end="")
    return 0


def cmd_queue(cfg: dict, args: argparse.Namespace) -> int:
    if args.execute or args.act:
        result = worker_mod.run_tick(cfg)
    elif args.tick:
        result = work_queue_mod.tick(cfg, dry_run=True)
    else:
        focus = str(daemon_mod.load_state(cfg).get("focus") or "")
        result = work_queue_mod.queue(cfg, goals_file=goals_mod.load(cfg), focus=focus)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


def _not_in_this_build(name: str) -> int:
    print(f"faraday {name} is not part of this build.", file=sys.stderr)
    return 2


def cmd_self_build(cfg: dict, args: argparse.Namespace) -> int:
    """One unattended shift, or the backlog it would choose from."""
    try:
        from . import self_build as self_build_mod
    except ImportError:
        return _not_in_this_build("self-build")
    if args.backlog:
        payload = self_build_mod.gaps_mod.scan(cfg, root=args.root)
        print(json.dumps(payload, indent=2))
        return 0
    improve_result = None
    if not args.dry_run and config_mod.get(cfg, "improve", "enabled", default=False) is True:
        improve_result = improve_cycle_mod.cycle(cfg, kind="nightly")
    result = self_build_mod.run_shift(
        cfg,
        root=args.root,
        hours=args.hours,
        max_items=args.items,
        dry_run=args.dry_run,
        no_commit=args.no_commit,
        do_preflight=not args.no_preflight,
        base_ref=args.base,
    )
    if improve_result is not None:
        result["improve_cycle"] = improve_result
        result["ok"] = bool(result.get("ok")) and bool(improve_result.get("ok"))
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def cmd_nightshift(cfg: dict, args: argparse.Namespace) -> int:
    """The owner's switch and window into the no-commit planning pass."""
    from . import units as units_mod

    if args.action == "report":
        from . import needs_owner as needs_owner_mod
        from . import nightshift_report as report_mod

        owner, retry = report_mod.classify(needs_owner_mod.open_items(cfg))
        text = report_mod.render(report_mod.finished_branches(config_mod.REPO_ROOT), owner, retry)
        if args.write:
            target = config_mod.data_dir(cfg) / "nightshift" / "MORNING.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            print(f"[faraday] morning handoff written to {target}")
        else:
            print(text, end="")
        return 0

    try:
        specs = units_mod.load()
    except units_mod.UnitError as exc:
        print(
            json.dumps(
                {"ok": False, "reason": f"cannot read daemon declarations: {exc}"},
                indent=2,
            )
        )
        return 1
    declared = True
    try:
        spec = units_mod.find(specs, "nightshift")
    except units_mod.UnitError:
        declared = False
        spec = units_mod.parse_daemon(units_mod.DEFAULT_NIGHTSHIFT)

    if args.action == "logs":
        argv = [
            "journalctl",
            "--user",
            "-u",
            "faraday-nightshift.service",
            "-n",
            str(max(1, args.lines)),
            "--no-pager",
        ]
        if args.follow:
            argv.append("-f")
        try:
            completed = subprocess.run(argv, check=False)
        except OSError as exc:
            print(f"[faraday] cannot read the journal: {exc}", file=sys.stderr)
            return 1
        return completed.returncode

    if args.action == "status":
        if not declared:
            result = {
                "ok": True,
                "declared": False,
                "enabled": False,
                "reason": "nightshift is not declared; `faraday nightshift on` adds it disabled-by-default then enables it",
                "declaration": spec.as_dict(),
            }
            print(json.dumps(result, indent=2, default=str))
            return 0
        rows = units_mod.runtime([spec])
        print(
            json.dumps(
                {
                    "ok": True,
                    "declared": True,
                    "enabled": spec.enabled,
                    "declaration": spec.as_dict(),
                    "runtime": rows[0] if rows else None,
                },
                indent=2,
                default=str,
            )
        )
        return 0

    enabled = args.action == "on"
    specs = units_mod.ensure(specs, spec)
    specs = units_mod.set_enabled(specs, "nightshift", enabled)
    try:
        path = units_mod.save(specs)
    except (OSError, units_mod.UnitError) as exc:
        print(f"[faraday] cannot save the declaration: {exc}", file=sys.stderr)
        return 1
    stopped = None
    if not enabled:
        # `apply` removes the manager link but intentionally leaves a running
        # unit alone; an explicit off must also stop it.
        stopped = units_mod.stop(spec)
    try:
        report = units_mod.apply(specs, reconcile=True, only={"nightshift"})
    except (OSError, subprocess.SubprocessError, units_mod.UnitError) as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "enabled": enabled,
                    "stopped": stopped,
                    "reason": f"{type(exc).__name__}: {exc}",
                },
                indent=2,
            )
        )
        return 1
    result = {
        "ok": not report.failed and (stopped is None or bool(stopped.get("ok"))),
        "enabled": enabled,
        "path": str(path),
        "report": report.as_dict(),
        "stopped": stopped,
    }
    if not result["ok"] and stopped is not None and not stopped.get("ok"):
        result["reason"] = "nightshift declaration saved, but the running unit did not stop"
    print(json.dumps(result, indent=2, default=str))
    return 0 if result["ok"] else 1


def cmd_daemon(cfg: dict, args: argparse.Namespace) -> int:
    """The operator surface for the scheduler, and its service entry point."""
    if getattr(args, "drift", False):
        from . import units as units_mod

        # `--drift` is the doctor: it answers the file question and the three
        # only the manager can answer (enabled, running, failed).
        result = units_mod.drift(units_mod.load(), check_manager=True)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ok") else 1
    if args.action == "status":
        result = daemon_mod.status(cfg)
    elif args.action == "doctor":
        result = daemon_mod.doctor(cfg)
    elif args.action == "pause":
        result = daemon_mod.pause(cfg, args.duration)
    elif args.action == "resume":
        result = daemon_mod.resume(cfg)
    else:
        result = daemon_mod.run_loop(cfg, iterations=args.iterations)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_desktop(cfg: dict, args: argparse.Namespace) -> int:
    """Look and act only inside a grant; the module refuses everything else."""
    if args.action == "status":
        result = desktop_mod.status(cfg)
    elif args.action == "windows":
        result = desktop_mod.windows(cfg)
        if result.get("ok"):
            result["focused_window"] = next(
                (item for item in result["windows"] if item.get("focused")), None
            )
    elif args.action == "grant":
        grant_reason = "owner cli grant" if args.reason is None else args.reason
        result = desktop_mod.grant(
            cfg,
            args.minutes,
            grant_reason,
            actor=args.actor,
            scopes=args.scope,
            windows=args.allow_window,
        )
    elif args.action == "revoke":
        result = desktop_mod.revoke(cfg, actor=args.actor)
    elif args.action == "look":
        region = None
        if args.region:
            try:
                values = tuple(int(part) for part in args.region.split(","))
            except ValueError:
                print("[faraday] --region wants four numbers: x,y,w,h", file=sys.stderr)
                return 2
            if len(values) != 4:
                print("[faraday] --region wants four numbers: x,y,w,h", file=sys.stderr)
                return 2
            region = values  # type: ignore[assignment]
        result = desktop_mod.screenshot(cfg, path=args.path, region=region)
    elif args.action == "click":
        result = desktop_mod.click(cfg, args.x, args.y, button=args.button, count=args.count)
    elif args.action == "type":
        result = desktop_mod.type_text(cfg, args.text)
    elif args.action == "key":
        result = desktop_mod.key(cfg, args.combo)
    elif args.action == "focus":
        result = desktop_mod.focus(cfg, args.window)
    elif args.action == "scroll":
        result = desktop_mod.scroll(cfg, args.x, args.y, clicks=args.clicks)
    elif args.action == "selftest":
        # Real XTEST against a window this process creates, inside the live grant.
        result = desktop_probe_mod.run_selftest(cfg, text=args.text or desktop_probe_mod.DEFAULT_TEXT)
    else:
        if not args.to:
            print("[faraday] drag wants --to X Y", file=sys.stderr)
            return 2
        result = desktop_mod.drag(cfg, (args.x, args.y), (args.to[0], args.to[1]), button=args.button)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_goals(cfg: dict, args: argparse.Namespace) -> int:
    """`--check` is the honest default: a typo is named, never acted on."""
    if args.scaffold:
        result = goals_mod.scaffold(cfg)
    elif args.backup:
        result = goals_mod.backup(cfg)
    elif args.status:
        result = goals_mod.status(cfg)
    else:
        loaded = goals_mod.load(cfg)
        result = {"ok": loaded.ok, **loaded.as_dict()}
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def _google_start(value: str) -> date | None:
    if not value:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone().date() if parsed.tzinfo else parsed.date()
    except ValueError:
        return None


def _google_plain(result: dict[str, Any]) -> None:
    moment = datetime.fromisoformat(result["at"])
    today = moment.astimezone().date()
    calendar = result["calendar"]
    for label, same_day in (("Today", True), ("Later this week", False)):
        print(label)
        if not calendar["ok"]:
            print(f"  could not be read: {calendar['error']}")
            continue
        matched = []
        for item in calendar["items"]:
            event_day = _google_start(item["start"])
            if event_day is not None and (event_day == today) is same_day:
                matched.append(item)
        if not matched:
            print("  Nothing scheduled.")
        for item in matched:
            when = item["start"]
            location = f" — {item['location']}" if item["location"] else ""
            print(f"  {when}  {item['title']}{location}")

    print("Tasks")
    tasks = result["tasks"]
    if not tasks["ok"]:
        print(f"  could not be read: {tasks['error']}")
    elif not tasks["items"]:
        print("  No tasks due.")
    else:
        for item in tasks["items"]:
            overdue = " (overdue)" if item["overdue"] else ""
            due = f" — {item['due']}" if item["due"] else ""
            print(f"  {item['title']}{due}{overdue}")

    print("Unread mail")
    mail = result["mail"]
    if not mail["ok"]:
        print(f"  could not be read: {mail['error']}")
    elif not mail["items"]:
        print("  None.")
    else:
        for item in mail["items"]:
            sender = item["from_name"] or item["from_address"]
            print(f"  {sender} — {item['subject']} ({item['date']})")


def cmd_google(cfg: dict, args: argparse.Namespace) -> int:
    del cfg
    try:
        if args.action == "connect":
            if not args.client:
                print("[faraday] google connect requires --client FILE", file=sys.stderr)
                return 2
            result = google_read_mod.connect(args.client)
        elif args.action == "disconnect":
            result = google_read_mod.disconnect()
        elif args.action == "brief":
            result = google_read_mod.brief()
        else:
            result = google_read_mod.status()
    except google_read_mod.GoogleError as exc:
        print(f"[faraday] google: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, indent=2, default=str))
    elif args.action == "brief":
        _google_plain(result)
    elif args.action == "status":
        state = "connected" if result["connected"] else "not connected"
        configured = "client file present" if result["client"] else "client file missing"
        print(f"Google is {state}; {configured}.")
    elif args.action == "connect":
        print("Google sign-in complete.")
    else:
        print("Google access disconnected.")
    return 0 if result.get("ok", True) else 1


def _accounts_plain(result: dict[str, Any]) -> None:
    for part, title in (("calendar", "Calendar"), ("tasks", "Tasks"), ("mail", "Unread mail")):
        section = result[part]
        print(title)
        if not section["ok"]:
            print(f"  could not be read: {section['error']}")
            continue
        if not section["items"]:
            print("  Nothing to read.")
            continue
        for item in section["items"]:
            account = f" ({item['account']})" if item.get("account") else ""
            if part == "calendar":
                location = f" — {item['location']}" if item.get("location") else ""
                print(f"  {item['start']}  {item['title']}{location}{account}")
            elif part == "tasks":
                due = f" — {item['due']}" if item.get("due") else ""
                overdue = " (overdue)" if item.get("overdue") else ""
                print(f"  {item['title']}{due}{overdue}{account}")
            else:
                sender = item.get("from_name") or item.get("from_address", "")
                print(f"  {sender} — {item['subject']} ({item['date']}){account}")


def cmd_accounts(cfg: dict, args: argparse.Namespace) -> int:
    del cfg
    import getpass

    from . import accounts
    from .accounts import caldav, ics, imap, microsoft, oauth, store

    action = args.action
    target = args.target
    args.provider = target if action == "add" else None
    args.id = target if action == "remove" else None
    if action not in {"add", "remove"} and target is not None:
        print(f"[faraday] accounts {action} does not accept an ID.", file=sys.stderr)
        return 2
    if action == "add" and args.provider not in {"google", "microsoft", "imap", "ics", "caldav"}:
        print("[faraday] accounts add requires a supported provider.", file=sys.stderr)
        return 2
    if action == "remove" and not args.id:
        print("[faraday] accounts remove requires an ID.", file=sys.stderr)
        return 2
    if action == "add" and (
        not isinstance(args.label, str) or not args.label.strip() or len(args.label) > 60
    ):
        print("[faraday] accounts add requires --label with 1 to 60 characters.", file=sys.stderr)
        return 2
    if action == "add" and args.provider == "google" and not args.client:
        print("[faraday] Google account requires --client FILE.", file=sys.stderr)
        return 2
    if action == "add" and args.provider == "microsoft" and not args.client_id:
        print("[faraday] Microsoft account requires --client-id.", file=sys.stderr)
        return 2
    if action == "add" and args.provider == "imap" and (
        not args.user or (not args.preset and not args.host)
    ):
        print("[faraday] IMAP account requires --host or --preset, and --user.", file=sys.stderr)
        return 2
    if action == "add" and args.provider == "ics" and not (args.url or args.url_stdin):
        print("[faraday] Calendar account requires --url.", file=sys.stderr)
        return 2
    if action == "add" and args.provider == "caldav" and (
        not (args.url or args.url_stdin) or not args.user
    ):
        print("[faraday] CalDAV account requires --url and --user.", file=sys.stderr)
        return 2
    try:
        if action == "list":
            result: Any = {"ok": True, "accounts": store.list_accounts()}
        elif action == "presets":
            result = {
                "ok": True,
                "presets": {
                    name: {"host": host, "port": port, "starttls": port != 993}
                    for name, (host, port, _loopback) in imap.PRESETS.items()
                },
            }
        elif action == "brief":
            result = accounts.brief()
        elif action == "remove":
            item = store.get_account(args.id)
            if item["provider"] == "google":
                result = google_read_mod.disconnect_account(args.id)
            else:
                result = store.remove_account(args.id)
            result["ok"] = True
            if item["provider"] == "microsoft":
                result["access_removal"] = microsoft.disconnect_message()
        elif action == "add":
            label = args.label
            provider = args.provider
            if len(store.list_accounts()) >= store.MAX_ACCOUNTS:
                raise store.AccountError("At most 20 accounts may be connected.")
            password = None
            private_url = None
            if provider in {"imap", "caldav"}:
                try:
                    password = (
                        sys.stdin.readline().rstrip("\r\n")
                        if args.password_stdin
                        else getpass.getpass("Password: ")
                    )
                except (EOFError, OSError):
                    print("[faraday] Password input was unavailable.", file=sys.stderr)
                    return 2
            if provider in {"ics", "caldav"}:
                try:
                    private_url = (
                        sys.stdin.readline().rstrip("\r\n")
                        if args.url_stdin
                        else getpass.getpass("Private calendar address: ")
                    )
                except (EOFError, OSError):
                    print("[faraday] Calendar address input was unavailable.", file=sys.stderr)
                    return 2
                if not private_url:
                    print("[faraday] Calendar address was empty.", file=sys.stderr)
                    return 2
            reads = {
                "google": ["calendar", "tasks", "mail"],
                "microsoft": ["calendar", "tasks", "mail"],
                "imap": ["mail"],
                "ics": ["calendar"],
                "caldav": ["calendar", "tasks"],
            }[provider]
            secret: dict[str, Any]
            if provider == "google":
                if not args.client:
                    print("[faraday] Google account requires --client FILE.", file=sys.stderr)
                    return 2
                record = google_read_mod.connect_account(args.client, label)
                result = {"ok": True, "account": record, "reads": record["reads"]}
                secret = {}
            elif provider == "microsoft":
                if not args.client_id:
                    print("[faraday] Microsoft account requires --client-id.", file=sys.stderr)
                    return 2
                secret = microsoft.authorize(args.client_id)
                # The consented calendar read proves access before credentials are saved.
                microsoft._get(secret, microsoft._url("/me/calendarView", {
                    "startDateTime": datetime.now().astimezone().isoformat(),
                    "endDateTime": (datetime.now().astimezone() + timedelta(days=7)).isoformat(),
                    "$select": "subject,start,end,isAllDay,location,webLink",
                    "$top": "1",
                }), prefer_utc=True)
            elif provider == "imap":
                if args.preset:
                    host, preset_port, bridge = imap.preset(args.preset)
                    port = args.port if args.port != 993 else preset_port
                else:
                    host, port, bridge = args.host, args.port, False
                if not host or not args.user or not password:
                    print("[faraday] IMAP account requires --host, --user and a password.", file=sys.stderr)
                    return 2
                allow_local = args.allow_local or (bridge and bool(args.trust_fingerprint))
                imap.read_mail(
                    host, port, args.user, password,
                    allow_local=allow_local, fingerprint=args.trust_fingerprint or "",
                )
                secret = {
                    "host": host, "port": port, "user": args.user, "password": password,
                    "allow_local": allow_local, "fingerprint": args.trust_fingerprint or "",
                }
            elif provider == "ics":
                status, _, payload = oauth.request(private_url, allow_local=args.allow_local)
                if status < 200 or status >= 300:
                    raise oauth.NetworkError(f"Calendar service returned HTTP {status}.")
                ics.parse_ics(payload, now=datetime.now().astimezone())
                secret = {"url": private_url, "allow_local": args.allow_local}
            else:
                if not args.user or not password:
                    print("[faraday] CalDAV account requires --user and a password.", file=sys.stderr)
                    return 2
                caldav.probe(private_url, args.user, password, allow_local=args.allow_local)
                secret = {
                    "url": private_url, "user": args.user, "password": password,
                    "allow_local": args.allow_local,
                }
            if provider != "google":
                record = store.create_account(provider, label, reads, secret)
                result = {"ok": True, "account": record, "reads": reads}
        else:
            result = {"ok": False, "error": "Unsupported accounts command."}
    except (store.AccountError, oauth.NetworkError, ics.IcsError, ValueError, google_read_mod.GoogleError) as exc:
        safe = str(exc)
        if args.json:
            result = {"ok": False, "error": safe}
        else:
            print(f"[faraday] accounts: {safe}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    elif action == "list":
        for item in result["accounts"]:
            print(f"{item['id']}  {item['provider']}  {item['label']}  {', '.join(item['reads'])}")
        if not result["accounts"]:
            print("No connected accounts.")
    elif action == "presets":
        for name, detail in result["presets"].items():
            print(f"{name}: {detail['host']}:{detail['port']}")
    elif action == "add":
        item = result["account"]
        print(f"Connected {item['label']}; reads {', '.join(result['reads'])}.")
    elif action == "remove":
        print(f"Removed {result['removed']}.")
        if result.get("access_removal"):
            print(result["access_removal"])
    elif action == "brief":
        _accounts_plain(result)
    return 0 if result.get("ok", True) else 1


def _improve_projects(cfg: dict, project: str | None) -> list[dict[str, Any]]:
    from . import paths

    configured_private = config_mod.get(cfg, "improve", "private_projects", default=[]) or []
    if isinstance(configured_private, str):
        configured_private = [configured_private]
    private_paths = {
        str(Path(str(value)).expanduser().resolve())
        for value in configured_private
    }

    def entry(path: str | Path, weight: Any = 1.0) -> dict[str, Any]:
        canonical = str(Path(path).expanduser().resolve())
        return {
            "path": canonical,
            "private": canonical in private_paths,
            "weight": weight,
        }

    if project:
        return [entry(project)]
    found: dict[str, dict[str, Any]] = {}
    database = paths.workbench_db()
    if database.is_file():
        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2)
            try:
                for row in connection.execute("SELECT path FROM projects ORDER BY path"):
                    found[str(Path(row[0]).expanduser().resolve())] = entry(row[0])
            finally:
                connection.close()
        except sqlite3.Error:
            # The scan itself reports an unreadable workbench source.
            pass
    own = entry(config_mod.REPO_ROOT, config_mod.get(cfg, "improve", "faraday_weight", default=1))
    found.setdefault(own["path"], own)
    return list(found.values())


def cmd_outbox(cfg: dict, args: argparse.Namespace) -> int:
    del cfg
    store = Outbox()
    action = getattr(args, "outbox_action", None) or "list"
    if action in {"permissions", "grant", "revoke"}:
        from . import outbox_grants

        try:
            if action == "permissions":
                current = outbox_grants.permissions(args.account)
                for permission, enabled in current.items():
                    print(f"{permission}: {'on' if enabled else 'off'}")
                return 0
            if action == "grant":
                if not sys.stdin.isatty():
                    print("[faraday] permission grant requires a real terminal", file=sys.stderr)
                    return 2
                outbox_grants.enable(
                    args.account, args.permission, from_address=args.from_address, client_id=args.client_id
                )
                print(f"{args.permission} enabled for account {args.account}.")
                return 0
            outbox_grants.disable(args.account, args.permission)
            print(f"{args.permission} disabled for account {args.account}.")
            return 0
        except (ValueError, OSError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
    if action == "read-one":
        if not sys.stdin.isatty():
            print("[faraday] reading a message requires a real terminal", file=sys.stderr)
            return 2
        try:
            confirmation = input('Type READ to view this message: ')
        except EOFError:
            print("[faraday] message read refused", file=sys.stderr)
            return 2
        if confirmation != "READ":
            print("[faraday] message read refused", file=sys.stderr)
            return 2
        try:
            transport = outbox_transports(store).get(args.account)
            if transport is None or not callable(getattr(transport, "read_one", None)):
                raise ValueError("no provider mail account is configured for this ID")
            message = transport.read_one(args.message_id)
        except (ValueError, OSError, OutboxError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        for field in ("From", "To", "Cc", "Subject", "Date", "Message-ID", "References"):
            print(f"{field}: {message.get(field, '')}")
        print(f"\n{message.get('body', '')}")
        return 0
    if action == "list":
        rows = store.list(states=("draft", "sending", "sent", "failed", "unknown"))
        if getattr(args, "json", False):
            print(json.dumps([row.as_dict() for row in rows], indent=2))
        else:
            for row in rows:
                print(f"{row.id}  {row.state}  {row.account}  {row.subject}")
            if not rows:
                print("No mail drafts.")
        return 0
    if action == "show":
        draft = store.get(args.id)
        if draft is None:
            print(f"[faraday] no draft {args.id!r}", file=sys.stderr)
            return 1
        if getattr(args, "json", False):
            print(json.dumps(draft.as_dict(), indent=2))
        else:
            print(f"ID: {draft.id}\nState: {draft.state}\nAccount: {draft.account}")
            print(f"From: {Outbox.display_address(draft.from_address)}")
            for label, field in (("To", "to"), ("Cc", "cc"), ("Bcc", "bcc")):
                print(
                    f"{label}: {', '.join(Outbox.display_address(address) for address in getattr(draft, field))}"
                )
            print(f"Subject: {draft.subject}")
            print(f"In-Reply-To: {draft.in_reply_to}\nReferences: {draft.references}")
            print(f"\n{draft.body}")
        return 0
    if action == "send":
        draft = store.get(args.id)
        if draft is None:
            print(f"[faraday] no draft {args.id!r}", file=sys.stderr)
            return 1
        print(f"ID: {draft.id}\nAccount: {draft.account}")
        print(f"From: {Outbox.display_address(draft.from_address)}")
        for label, field in (("To", "to"), ("Cc", "cc"), ("Bcc", "bcc")):
            print(
                f"{label}: {', '.join(Outbox.display_address(address) for address in getattr(draft, field))}"
            )
        print(f"Subject: {draft.subject}")
        print(f"In-Reply-To: {draft.in_reply_to}\nReferences: {draft.references}")
        print(f"\n{draft.body}")
        if not sys.stdin.isatty():
            print("[faraday] send refused: a real terminal is required", file=sys.stderr)
            return 2
        try:
            confirmation = input('Type SEND to send exactly this draft: ')
        except EOFError:
            print("[faraday] send refused", file=sys.stderr)
            return 2
        if confirmation != "SEND":
            print("[faraday] send refused", file=sys.stderr)
            return 2
        try:
            transport = outbox_transports(store).get(draft.account)
            if transport is None:
                raise ValueError("no mail transport is configured for this account")
            sent = store.send(draft.id, store.digest(draft), transport)
        except (ValueError, OSError, OutboxError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(f"State: {sent.state}")
        if sent.state == "unknown":
            print("Check the Sent folder; this message will not be retried.")
        elif sent.detail:
            print(sent.detail)
        return 0 if sent.state == "sent" else 1
    if action == "delete":
        try:
            print(store.delete(args.id).state)
            return 0
        except (ValueError, OutboxError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
    if action == "add-smtp":
        from . import paths
        from .outbox_smtp import SMTPTransport, owner_password

        config = {
            "host": args.host,
            "port": args.port,
            "from_address": args.from_address,
            "username": args.username or args.from_address,
            "allow_local": args.allow_local,
        }
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", args.id) or args.id in {".", ".."}:
            print("[faraday] account ID must use letters, numbers, dot, underscore or dash", file=sys.stderr)
            return 2
        try:
            secret_path = paths.home() / "outbox" / args.id / "secret.json"
            transport = SMTPTransport(
                args.id, config, secret_path=secret_path, allow_local=args.allow_local
            )
            transport.set_password(
                owner_password(password_stdin=args.password_stdin)
            )
            store.add_smtp_account(args.id, config, can_send=args.enable_send)
        except (OSError, ValueError, OutboxError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        print(f"SMTP account {args.id} added; sending {'enabled' if args.enable_send else 'disabled'}.")
        return 0
    if action == "remove-account":
        removed = store.remove_account(args.id)
        if not removed:
            print(f"[faraday] no mail account {args.id!r}", file=sys.stderr)
            return 1
        from . import paths

        secret_path = paths.home() / "outbox" / args.id / "secret.json"
        try:
            secret_path.unlink(missing_ok=True)
        except OSError as exc:
            print(f"[faraday] account removed but password file could not be removed: {exc}", file=sys.stderr)
            return 1
        print(f"Removed SMTP account {args.id}.")
        return 0
    return 2


def _improve_lessons(cfg: dict, args: argparse.Namespace) -> int:
    store = improve_lessons_mod.LessonStore(config_mod.data_dir(cfg) / "improve-lessons.db")
    try:
        if args.action == "forget":
            if not store.forget(args.id):
                print(f"[faraday] no lesson {args.id!r}", file=sys.stderr)
                return 1
            print(json.dumps({"forgot": args.id}) if args.json else f"Forgot {args.id}.")
            return 0
        rows = store.list(str(Path(args.project).expanduser().resolve()) if args.project else None)
    except (sqlite3.Error, OSError) as exc:
        print(f"[faraday] improve: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"lessons": rows}, indent=2))
    else:
        print("\n".join(f"{row['id']} {improve_lessons_mod.lines([row])}" for row in rows) or "No lessons yet.")
    return 0


def cmd_improve(cfg: dict, args: argparse.Namespace) -> int:
    if args.action in {"show", "decline", "never", "apply", "undo", "forget"} and not args.id:
        print(f"[faraday] improve {args.action} requires an ID", file=sys.stderr)
        return 2
    if args.action not in {"show", "decline", "never", "apply", "undo", "forget"} and args.id:
        print(f"[faraday] improve {args.action} does not take an ID", file=sys.stderr)
        return 2
    if args.action in {"lessons", "forget"}:
        return _improve_lessons(cfg, args)
    try:
        if args.action == "cycle":
            result = improve_cycle_mod.cycle(cfg, kind=args.kind)
        elif args.action == "report":
            result = improve_report_mod.report(cfg, kind=args.kind)
        elif args.action == "scan":
            projects = _improve_projects(cfg, args.project)
            report = improve_scan_mod.scan(cfg, projects)
            if not args.dry_run:
                store = OpportunityStore(config_mod.data_dir(cfg) / "improve.db")
                stored = [
                    store.add(
                        item["project"],
                        item["kind"],
                        item["title"],
                        cause=item["cause"],
                        evidence=item["evidence"],
                        score=item["score"],
                        weight=item["weight"],
                        local_only=item["local_only"],
                    )
                    for item in report["opportunities"]
                ]
                report["stored"] = len(stored)
            else:
                report["dry_run"] = True
            result: Any = report
        else:
            store = OpportunityStore(config_mod.data_dir(cfg) / "improve.db")
            project = str(Path(args.project).expanduser().resolve()) if args.project else None
            if args.action == "recover":
                result = {"recovered": improve_apply_mod.recover(store, project)}
            elif args.action == "list":
                result = {"opportunities": store.list(project=project)}
            elif args.action == "cards":
                result = {"cards": improve_apply_mod.cards(store, project)}
            elif args.action == "show":
                row = store.get(args.id)
                if row is None or (project is not None and row["project"] != project):
                    print(f"[faraday] no opportunity {args.id!r}", file=sys.stderr)
                    return 1
                result = row
            elif args.action in {"decline", "never"}:
                row = store.get(args.id)
                if row is None or (project is not None and row["project"] != project):
                    print(f"[faraday] no opportunity {args.id!r}", file=sys.stderr)
                    return 1
                destination = "declined" if args.action == "decline" else "never"
                result = store.advance(
                    args.id,
                    destination,
                    "owner declined this opportunity"
                    if destination == "declined"
                    else "owner marked this opportunity never",
                )
            elif args.action == "apply":
                row = store.get(args.id)
                if row is None or (project is not None and row["project"] != project):
                    print(f"[faraday] no opportunity {args.id!r}", file=sys.stderr)
                    return 1
                card = row.get("card") or {}
                print(json.dumps(card, indent=2, ensure_ascii=True))
                if not sys.stdin.isatty():
                    print("[faraday] apply refused: a real terminal is required", file=sys.stderr)
                    return 2
                try:
                    confirmation = input("Type APPLY to apply exactly this card: ")
                except EOFError:
                    print("[faraday] apply refused", file=sys.stderr)
                    return 2
                if confirmation != "APPLY":
                    print("[faraday] apply refused", file=sys.stderr)
                    return 2
                token = store.issue_approval(args.id)
                result = improve_apply_mod.apply(store, args.id, token)
            elif args.action == "undo":
                row = store.get(args.id)
                if row is None or (project is not None and row["project"] != project):
                    print(f"[faraday] no opportunity {args.id!r}", file=sys.stderr)
                    return 1
                result = improve_apply_mod.undo(store, args.id)
            else:
                result = store.stats()
                if project is not None:
                    result["projects"] = {
                        key: value
                        for key, value in result["projects"].items()
                        if key == project
                    }
        if args.action == "report" and not args.json:
            print(result["text"])
            return 0
        if args.action == "list":
            rows = result["opportunities"]
            if args.json:
                print(json.dumps(result, indent=2, default=str))
            else:
                for row in rows:
                    print(
                        f"{row['id']}  {row['state']}  {row['kind']}  "
                        f"{row['project']}  {row['title']}"
                    )
                if not rows:
                    print("No improvement opportunities.")
            return 0
    except (
        ImproveStoreError,
        ImproveTransitionError,
        ImproveApprovalError,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:
        print(f"[faraday] improve: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(json.dumps(result, indent=2, default=str))
    return 1 if args.action == "scan" and result.get("problems") else 0


def _write_result(path: str, payload: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    os.replace(temporary, target)


def cmd_sprint(cfg: dict, args: argparse.Namespace) -> int:
    if args.job_file:
        # The supervised child entry: one job in, one outcome out. The parent
        # reads this file, so the unit cannot "succeed" by printing to a log.
        try:
            job = json.loads(Path(args.job_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[faraday] cannot read job file: {exc}", file=sys.stderr)
            return 2
        if not isinstance(job, dict):
            print("[faraday] job file must contain one job object", file=sys.stderr)
            return 2
        result = sprint_mod.run_sprint(cfg, job)
        if args.result:
            _write_result(args.result, result)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("outcome") != "blocked" else 1

    focus = str(daemon_mod.load_state(cfg).get("focus") or "")
    plan = sprint_mod.candidate_jobs(cfg, focus=focus)
    if args.dry_run or not args.next:
        print(json.dumps(plan, indent=2, default=str))
        return 0
    job = plan.get("top")
    if not job:
        print(json.dumps({"ok": False, "reason": plan.get("reason") or "no eligible job"}, indent=2))
        return 1
    result = sprint_mod.run_supervised(cfg, job)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_watch(cfg: dict, args: argparse.Namespace) -> int:
    entries = [
        entry
        for entry in active_agents_mod.active()
        if entry.get("watch_log") and (not args.name or entry["provider"] == args.name)
    ]
    file_path = Path(args.file) if args.file else None
    if file_path is not None:
        chosen = next(
            (entry for entry in entries if Path(entry["watch_log"]) == file_path), None
        )
    elif entries:
        chosen = entries[0]
        file_path = Path(chosen["watch_log"])
    else:
        print("[faraday] no active watch run to follow")
        return 1
    if file_path is None:
        print("[faraday] no active watch run to follow")
        return 1
    if chosen is not None:
        token = chosen["token"]

        def alive() -> bool:
            return any(entry["token"] == token for entry in active_agents_mod.active())

    else:
        alive = None
    linger = args.linger if args.linger is not None else watchlog_mod.linger_s(cfg)
    return watchlog_mod.follow(file_path, linger_s=linger, alive=alive)


def cmd_watchman(cfg: dict, args: argparse.Namespace) -> int:
    report = watchman_mod.sweep(cfg)
    if not args.dry_run:
        report["queued"] = watchman_mod.queue_owner(cfg, report)
    print(json.dumps(report, indent=2, default=str))
    if args.notify:
        critical = int(report["counts"].get("critical") or 0)
        text = (
            f"Faraday watchman — {report['counts']['findings']} finding(s), "
            f"{critical} critical, {report['counts']['unavailable']} check(s) unavailable."
        )
        notifier = build_notifier(cfg)
        try:
            notifier.send(text)
        except NotifyError as exc:
            print(f"[faraday] notify failed: {exc}", file=sys.stderr)
    return 1 if int(report["counts"].get("critical") or 0) else 0


def cmd_pulse(cfg: dict, args: argparse.Namespace) -> int:
    payload = telemetry_mod.build(cfg, kind=args.kind)
    if args.send and payload.get("text"):
        payload["delivery"] = telemetry_mod.deliver(cfg, payload["text"], notifier=build_notifier(cfg))
    print(json.dumps(payload, indent=2, default=str))
    return 0


def _agentic_benchmark(cfg: dict, args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from . import agent_bench
    from . import paths as paths_mod

    tasks = agent_bench.load_tasks()
    if not args.run:
        result = {
            "ok": True,
            "digest": agent_bench.digest(tasks),
            "version": tasks.get("version"),
            "tasks": [task["id"] for task in tasks["tasks"]],
        }
        print(json.dumps(result, indent=2))
        return 0
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    root = paths_mod.subdir("bench") / f"agentic-{stamp}"
    try:
        report = agent_bench.run(cfg, tasks, work_root=root / "work", only=args.task)
    except agent_bench.BenchError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    target = root / "report.json"
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report["saved"] = str(target)
    print(json.dumps(report, indent=2, default=str))
    return 0


def cmd_benchmark(cfg: dict, args: argparse.Namespace) -> int:
    if getattr(args, "agentic", False):
        return _agentic_benchmark(cfg, args)
    if args.compare:
        before = json.loads(Path(args.compare[0]).read_text(encoding="utf-8"))
        after = json.loads(Path(args.compare[1]).read_text(encoding="utf-8"))
        result = benchmark_mod.compare(before, after)
    else:
        try:
            frozen = benchmark_mod.load_tasks(benchmark_mod.tasks_path(cfg))
        except (OSError, ValueError) as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        if not args.run and not args.answers:
            result = {
                "ok": True,
                "digest": frozen["digest"],
                "version": frozen["version"],
                "frozen": frozen["frozen"],
                "tasks": [task["id"] for task in frozen["tasks"]],
            }
        else:
            answers = None
            if args.answers:
                answers = json.loads(Path(args.answers).read_text(encoding="utf-8"))
            result = benchmark_mod.run(cfg, tasks=frozen, answers=answers)
            result["saved"] = str(benchmark_mod.save(cfg, result))
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_probe(cfg: dict, args: argparse.Namespace) -> int:
    """Measure one model on this card before the roster promises anything."""
    from . import probe as probe_mod

    think = None if args.think is None else args.think == "on"
    try:
        report = probe_mod.run(
            cfg,
            args.model,
            context=int(args.context),
            trials=int(args.trials),
            think=think,
            with_smoke=bool(args.smoke),
            timeout=float(args.timeout),
        )
    except probe_mod.ProbeError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    report["saved"] = str(probe_mod.save(cfg, report, directory=args.out))
    print(json.dumps(report, indent=2, default=str))
    if args.markdown:
        print("\n" + probe_mod.markdown(report))
    return 0


def cmd_mission(cfg: dict, args: argparse.Namespace) -> int:
    """Conduct Freebuff; never commit, merge or push."""
    try:
        from . import conductor as conductor_mod
    except ImportError:
        return _not_in_this_build("mission")
    result = conductor_mod.run_mission(
        cfg,
        root=args.root,
        hours=args.hours,
        max_turns=args.turns,
        provider=args.provider,
        dry_run=args.dry_run,
        base_ref=args.base,
        brief=args.brief,
    )
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def cmd_autonomy(cfg: dict, args: argparse.Namespace) -> int:
    """What the worker did, most recent last. The answer to "what ran overnight"."""
    path = work_queue_mod.journal_path(cfg)
    lines = []
    if path.is_file():
        raw = path.read_text(encoding="utf-8").splitlines()[-max(1, args.tail) :]
        for line in raw:
            try:
                lines.append(json.loads(line))
            except json.JSONDecodeError:
                lines.append({"unparsed": line})
    summary = worker_mod.overnight(cfg, path=path)
    print(json.dumps({"ok": True, "path": str(path), "summary": summary, "lines": lines}, indent=2))
    return 0


WORKBENCH_DEFAULT_URL = "http://127.0.0.1:8123/"


def dashboard_url(cfg: dict, override: str | None = None) -> str:
    """The web workbench URL: the site origin plus `/faraday/`."""
    if override:
        base = str(override).strip()
    else:
        base = str(config_mod.get(cfg, "operator", "site", "url", default="") or "").strip()
    base = base or WORKBENCH_DEFAULT_URL
    if not base.endswith("/"):
        base += "/"
    return base + "faraday/"


def dashboard_answers(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    """Is the host that serves the workbench up?

    A 401 or a login redirect means the site is answering and the owner
    gate is doing its job, so those count as up. An unmeasured connection is
    not a pass (AGENTS.md).
    """
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return True, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        return exc.code < 500, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        # A refused connection is a named refusal, not a traceback.
        return False, f"{type(exc).__name__}: {exc}"


def _start_embedded_control(
    cfg: dict | None, host: object, config_path: str | None = None
) -> tuple[object, object] | None:
    """Start an in-process control server when no external daemon answers."""
    import threading
    import time
    from .control import server as control_server

    eff_cfg = cfg
    if not isinstance(eff_cfg, dict) or not eff_cfg:
        try:
            eff_cfg = config_mod.load(config_path)
        except config_mod.ConfigError:
            return None
    try:
        server = control_server.make_server(
            eff_cfg,
            socket_path=host.socket_path,
            token_path=host.token_path,
            start_publisher=True,
        )
    except OSError:
        return None
    thread = threading.Thread(
        target=server.serve_forever, name="faraday-control-embedded", daemon=True
    )
    thread.start()
    for _ in range(30):
        if all(host.control_ready().values()):
            break
        time.sleep(0.05)
    return server, thread


def _serve_local_workbench(
    args: argparse.Namespace,
    *,
    app_path: str | None = None,
    app_query: str = "",
    app_hash: str = "",
    opener: Callable[[str], object] | None = None,
    cfg: dict | None = None,
) -> int:
    """Serve the local bundle and optionally open its launch URL."""
    import contextlib
    from urllib.parse import quote
    from .workbench import host as host_mod

    host = host_mod.WorkbenchHost(port=int(getattr(args, "port", 0) or 0))
    embedded: tuple[object, object] | None = None
    try:
        launch = host.start()
    except host_mod.HostError as exc:
        print(json.dumps({"ok": False, "mode": "local", "reason": str(exc)}, indent=2))
        return 1
    control = host.control_ready()
    if (
        not all(control.values())
        and not getattr(args, "no_control", False)
        and hasattr(host, "socket_path")
        and hasattr(host, "token_path")
    ):
        embedded = _start_embedded_control(cfg, host, getattr(args, "config", None))
        if embedded is not None:
            control = host.control_ready()
    project_arg = getattr(args, "project", None)
    route_hash = ""
    if project_arg:
        project_dir = Path(str(project_arg)).expanduser().resolve()
        if project_dir.is_dir():
            if cfg:
                with contextlib.suppress(Exception):
                    from .workbench.workspaces import WorkspaceService

                    WorkspaceService(cfg).add_extra_root(project_dir)
            if app_path != "live.html":
                route_hash = f"#/build/{quote(str(project_dir), safe='')}"
    plain = host.url(launch=False)
    query = launch.partition("?")[2]
    if app_path:
        plain += app_path
    if app_query:
        plain += f"?{app_query}"
        launch = f"{plain}&{query}" if query else plain
    elif app_path:
        launch = plain + (f"?{query}" if query else "")
    if route_hash:
        plain += route_hash
        launch += route_hash
    elif app_hash:
        plain += app_hash
        launch += app_hash
    print(
        json.dumps(
            {
                "ok": True,
                "mode": "local",
                "url": launch,
                "url_plain": plain,
                "control": control,
                "stop": "Ctrl+C",
            },
            indent=2,
        ),
        flush=True,
    )
    if not all(control.values()):
        print(
            "[faraday] the control service is not reachable; the shell loads but its API refuses",
            file=sys.stderr,
            flush=True,
        )
    if not getattr(args, "no_open", False):
        if opener is None:
            import webbrowser

            webbrowser.open(launch)
        else:
            opener(launch)
    try:
        host.wait()
    except KeyboardInterrupt:
        print("\n[faraday] workbench host stopped")
    finally:
        host.close()
        if embedded is not None:
            server, _ = embedded
            with contextlib.suppress(Exception):
                server.shutdown()
            with contextlib.suppress(Exception):
                server.server_close()
    return 0


def cmd_workbench(cfg: dict, args: argparse.Namespace) -> int:
    """Retired alias: the older workbench moved into the App Dashboard."""
    print(
        "[faraday] `faraday workbench` is retired; all screens now live in the App Dashboard (`faraday dashboard`).",
        file=sys.stderr,
    )
    return _serve_local_workbench(args, cfg=cfg, app_path=APP_PATH, app_hash="#/dashboard")


def cmd_dashboard(cfg: dict, args: argparse.Namespace) -> int:
    """Serve the workbench web app here, or start the Textual plane with --textual.

    The default serves this repository's `web/workbench` bundle on loopback, so
    the command does not depend on the site mount in another checkout.
    `--url` keeps that mount as an alternative rather than a requirement.
    """
    if getattr(args, "textual", False):
        from .dashboard import app as dashboard_app

        return dashboard_app.run(cfg, resume_id=getattr(args, "resume", None))
    no_open = bool(getattr(args, "no_open", False))
    override = getattr(args, "url", None)
    if override:
        url = dashboard_url(cfg, override)
        reachable, detail = dashboard_answers(url)
        if not reachable:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "mode": "mount",
                        "url": url,
                        "reason": f"the workbench mount is not answering ({detail})",
                        "hint": (
                            "drop --url to serve this checkout on loopback, "
                            "or use `faraday dashboard --textual`"
                        ),
                    },
                    indent=2,
                )
            )
            return 1
        opened = False
        if not no_open:
            import webbrowser

            opened = bool(webbrowser.open(url))
        print(
            json.dumps(
                {"ok": True, "mode": "mount", "url": url, "opened": opened, "detail": detail},
                indent=2,
            ),
            flush=True,
        )
        return 0 if opened or no_open else 1

    return _serve_local_workbench(args, cfg=cfg, app_path=APP_PATH, app_hash="#/dashboard")


def cmd_app(cfg: dict, args: argparse.Namespace) -> int:
    """Serve this checkout's workbench and open its App, Live, or Node page."""
    node_mode = bool(getattr(args, "node", False))
    live_mode = bool(getattr(args, "live", False)) or node_mode
    return _serve_local_workbench(
        args,
        app_path="live.html" if live_mode else APP_PATH,
        app_query="node=1" if node_mode else "",
        opener=open_app,
        cfg=cfg,
    )


def cmd_control(cfg: dict, args: argparse.Namespace) -> int:
    if args.install:
        from .control import install as control_install

        result = control_install.install(
            cfg, dry_run=args.dry_run, socket_path=args.socket, token_path=args.token_file
        )
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ok") else 1
    from .control import server as control_server

    return control_server.run(cfg, socket_path=args.socket, token_path=args.token_file)


def cmd_eye(cfg: dict, args: argparse.Namespace) -> int:
    return eye_run.run(cfg, args)


def cmd_site(cfg: dict, args: argparse.Namespace) -> int:
    from . import sites as sites_mod

    del cfg
    try:
        if args.site_action == "list":
            rows = sites_mod.load()
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows or []:
                    print(f"  {row['slug']:<24} {row['url']:<28} {row['path']}")
                if not rows:
                    print("[faraday] no sites yet: faraday site new \"Name\"")
            return 0
        if args.site_action == "remove":
            removed = sites_mod.unregister(args.slug)
            print(f"[faraday] {'stopped watching' if removed else 'no registered site'} {args.slug}")
            return 0 if removed else 1
        slug = sites_mod.slugify(args.name)
        taken = {int(row.get("port") or 0) for row in sites_mod.load()}
        port = args.port
        if port is None:
            port = next(candidate for candidate in range(8200, 9000) if candidate not in taken)
        if not args.no_register:
            sites_mod.check_available(args.name, port)
        target = Path(args.dir).expanduser() if args.dir else Path.home() / "Sites" / slug
        site = sites_mod.scaffold(args.name, target, port=port)
        if not args.no_register:
            sites_mod.register(site)
    except sites_mod.SiteError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    print(f"[faraday] created {site['name']} in {site['path']}")
    print(f"  run it:      cd {site['path']} && PORT={site['port']} node server/server.mjs")
    print(f"  site:        {site['url']}")
    print(f"  dashboard:   {site['dashboard_url']}  (loopback only)")
    print("  host it:     mkdir -p ~/.config/systemd/user && "
          f"cp {site['path']}/deploy/{site['unit']} ~/.config/systemd/user/ && "
          f"systemctl --user daemon-reload && systemctl --user enable --now {site['unit']}")
    if not args.no_register:
        print("  watched by:  faraday check")
    return 0


def cmd_models(cfg: dict, args: argparse.Namespace) -> int:
    from . import hardware, modelplan

    del cfg
    catalog = modelplan.load_catalog()
    if args.models_action == "catalog":
        print(modelplan.render_catalog(catalog))
        return 0
    plan = modelplan.recommend(hardware.detect(), catalog, context=max(2048, int(args.context)))
    if args.json:
        print(json.dumps(modelplan.as_dict(plan, catalog.updated), indent=2))
    else:
        print(modelplan.render(plan))
    return 0


def cmd_doctor(cfg: dict, args: argparse.Namespace) -> int:
    from . import doctor
    from . import paths
    from .learn import should_offer, mark_offered

    # Dispatched before the config loads so a missing or broken config is a
    # reported failed check, not an exit before the doctor runs.
    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as exc:
        cfg = {"_config_error": str(exc)}
    report = doctor.run_doctor(cfg)
    print(json.dumps(report, indent=2))
    # stdout stays pure JSON, and only a person at a terminal gets the offer: a timer or CI run
    # of the doctor must not use it up.
    if sys.stderr.isatty() and should_offer(cfg, home=paths.home()):
        print("[faraday] run `faraday learn` to capture what your assistants know about you", file=sys.stderr)
        try:
            mark_offered(paths.home())
        except OSError:
            pass  # read-only home: skip silently
    return 0 if report["ok"] else 1


def cmd_init(cfg: dict, args: argparse.Namespace) -> int:
    engine_arg = "hosted" if args.engine == "cloud" else args.engine
    if args.json:
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink):
            result = init_wizard.run_init(
                cfg,
                experience_level=args.experience,
                engine=engine_arg,
                stdin=None if args.non_interactive else sys.stdin,
                stdout=sys.stdout,
            )
        print(json.dumps(result, indent=2, default=str))
    else:
        result = init_wizard.run_init(
            cfg,
            experience_level=args.experience,
            engine=engine_arg,
            stdin=None if args.non_interactive else sys.stdin,
            stdout=sys.stdout,
        )
        model = result.get("recommended_model") or "none found on this machine"
        print(f"Recommended local worker: {model}")
        hint = result.get("sandbox_hint")
        if hint:
            print(f"Sandbox: not ready. {hint}")
    return 0 if result.get("ok") else 1


def cmd_plugins(cfg: dict, args: argparse.Namespace) -> int:
    from . import plugin_api
    from . import plugin_config

    del args
    registry = plugin_api.load_plugins(cfg)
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
                "config_errors": config_errors,
            },
            indent=2,
        )
    )
    return 0


def cmd_ext(cfg: dict, args: argparse.Namespace) -> int:
    from . import plugin_api

    entry = plugin_api.load_plugins(cfg).commands.get(args.ext_command)
    if entry is None:
        print(f"[faraday] no plugin command {args.ext_command!r}; see `faraday plugins`", file=sys.stderr)
        return 2
    try:
        return int(entry.handler(list(args.ext_args)) or 0)
    except Exception as exc:  # noqa: BLE001 - a plugin's crash is one line, not a trace
        print(f"[faraday] plugin command {entry.name!r} ({entry.plugin}) failed: {exc}", file=sys.stderr)
        return 1


def cmd_acp(cfg: dict, args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from . import acp as acp_mod
    from . import acp_client

    agent = getattr(args, "ask", None)
    if agent is not None:
        if agent not in acp_client.AGENTS:
            print(
                f"[faraday] unknown agent {agent!r}; choose one of {', '.join(acp_client.AGENTS)}",
                file=sys.stderr,
            )
            return 2
        prompt = getattr(args, "prompt", None)
        if not prompt:
            print("[faraday] acp --ask needs a prompt", file=sys.stderr)
            return 2
        from . import seats

        if seats.sensitive(cfg, prompt):
            print(
                "[faraday] acp: this mentions something you marked private; it was not sent",
                file=sys.stderr,
            )
            return 1
        try:
            reply = acp_client.ask(
                acp_client.AGENTS[agent],
                prompt,
                Path(args.cwd),
                timeout_s=args.timeout,
            )
        except acp_client.AcpError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(asdict(reply), ensure_ascii=False))
        else:
            print(reply.text)
        return 0 if reply.stop_reason == "end_turn" else 1
    if getattr(args, "prompt", None) is not None:
        print("[faraday] a prompt needs --ask AGENT", file=sys.stderr)
        return 2

    # stdout belongs to the protocol: anything a library prints goes to stderr.
    protocol = sys.stdout
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        protocol.reconfigure(encoding="utf-8")
    with contextlib.redirect_stdout(sys.stderr):
        return acp_mod.serve(cfg, stdin=sys.stdin, stdout=protocol)


def cmd_run(cfg: dict, args: argparse.Namespace) -> int:
    from . import headless
    from . import repl as repl_mod

    prompt = repl_mod._read_stdin() if args.prompt == "-" else args.prompt
    return headless.run_headless(
        cfg,
        prompt,
        args.workspace,
        agent=args.agent,
        mode=args.mode,
        approve=args.approve,
        fmt=args.run_format,
        timeout_s=args.timeout,
        max_steps=args.max_steps,
        until=args.until,
    )


def cmd_plan(cfg: dict, args: argparse.Namespace) -> int:
    """Run a plan file task by task."""
    from . import planrun

    try:
        results = planrun.run_plan(
            Path(args.plan),
            Path(args.workspace),
            until=args.until,
            tries=args.tries,
            runner=planrun.headless_runner(cfg),
            commit=planrun.git_commit,
        )
    except (OSError, RuntimeError) as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    for result in results:
        print(result.note or f"{result.ident} {result.title}: {result.status}")
    last = results[-1].status if results else "ok"
    return 0 if last == "ok" else (1 if last == "failed" else 2)


def cmd_repl(cfg: dict, args: argparse.Namespace) -> int:
    from . import repl as repl_mod

    if args.exec_line is not None and args.print_prompt is not None:
        print("[faraday] use either --exec or -p, not both", file=sys.stderr)
        return 2
    line = args.print_prompt if args.print_prompt is not None else args.exec_line
    if args.exec_format != "text" and line is None:
        print("[faraday] --format needs --exec or -p", file=sys.stderr)
        return 2
    return repl_mod.run(
        cfg,
        exec_line=line,
        exec_format=args.exec_format,
        provider=args.provider or "",
        cwd=args.cwd,
        no_tui=args.no_tui,
        resume_id=args.resume,
        fork=args.fork,
        mode=args.mode,
        perms=args.perms,
        allow=args.allow,
        deny=args.deny,
        backdrop=args.backdrop,
        transparent=True if args.transparent is None else args.transparent,
    )


def cmd_units(cfg: dict, args: argparse.Namespace) -> int:
    """daemons.json is the declaration; the units are rendered from it."""
    from . import units as units_mod

    if args.action == "sync-site":
        result = units_mod.sync_site(
            cfg,
            dry_run=not args.apply or args.dry_run,
            daemons_path=args.file,
            run=not args.dry_run,
        )
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ok", True) else 1
    if args.action == "seed":
        result = units_mod.seed(overwrite=args.force)
    else:
        specs = units_mod.load()
        if args.action == "list":
            result = {"ok": True, "daemons": [spec.as_dict() for spec in specs]}
        elif args.action == "drift":
            # The operator command is the honest one: compare the declaration,
            # the manager, and the units this checkout ships. `--files-only`
            # keeps the old cheap mode for a script that has no user bus.
            result = units_mod.drift(
                specs,
                check_manager=not args.files_only,
                check_shipped=not args.files_only,
            )
        elif args.action == "apply":
            report = units_mod.apply(specs, run=not args.dry_run, reconcile=args.reconcile)
            # A failed enable/start/restart is not a successful apply.
            result = {"ok": not report.failed, **report.as_dict()}
        else:
            if not args.file:
                print("[faraday] upsert needs --file <daemon.json>", file=sys.stderr)
                return 2
            payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
            spec = units_mod.parse_daemon(payload)
            units_mod.save(units_mod.upsert(specs, spec))
            result = {"ok": True, "daemon": spec.name, "path": str(units_mod.paths.daemons_file())}
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok", True) else 1


def cmd_auth(cfg: dict, args: argparse.Namespace) -> int:
    if args.status:
        result = authwatch_mod.status(cfg)
    else:
        result = authwatch_mod.run(cfg, notifier=build_notifier(cfg), notify=args.notify)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_weekly(cfg: dict, args: argparse.Namespace) -> int:
    from . import weekly as weekly_mod

    # The default is a read-only report. A pass that can unload the owner's
    # resident model is an explicit `--live`, not something a bare command does.
    if args.force and not args.live:
        result: dict = {
            "ok": False,
            "reason": "--force applies only with --live; the default weekly command is read-only",
        }
    elif args.status or not (args.dry_run or args.live):
        result = weekly_mod.status(cfg)
        result["mode"] = "read-only"
        result["next"] = "pass --live to run the pass, or --dry-run to inspect it"
    elif args.dry_run:
        result = weekly_mod.run(cfg, dry_run=True, force=args.force)
    else:
        result = weekly_mod.run(cfg, live=True, force=args.force)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_drive(cfg: dict, args: argparse.Namespace) -> int:
    try:
        from . import drive as drive_mod
    except ImportError:
        return _not_in_this_build("drive")

    if args.action == "begin":
        result = drive_mod.begin(
            cfg, goal=args.goal, minutes=args.minutes, steps=args.steps
        )
    else:
        result = drive_mod.action(cfg, args.action, reason=args.reason)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_actions(cfg: dict, args: argparse.Namespace) -> int:
    from . import playbooks as playbooks_mod

    if args.name:
        book = playbooks_mod.find(args.cwd or ".", args.name)
        result = {"ok": book is not None, "playbook": book.as_dict() if book else None}
    else:
        found = playbooks_mod.discover(args.cwd or ".")
        result = {
            "ok": found.get("ok"),
            "path": found.get("path"),
            "playbooks": [book.as_dict() for book in found.get("books") or []],
            "reason": found.get("reason"),
        }
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_cadence(cfg: dict, args: argparse.Namespace) -> int:
    """Inspect or steer the autonomous loop without opening the dashboard."""
    from . import autonomy as autonomy_mod
    from . import daemon as daemon_mod

    if args.action == "status":
        result = autonomy_mod.status(cfg)
        result["paused"] = bool(daemon_mod.is_paused(cfg))
    elif args.action == "pause":
        result = daemon_mod.pause(cfg, args.duration)
    elif args.action == "resume":
        result = daemon_mod.resume(cfg)
    elif args.action == "focus":
        facet = str(args.facet or "").strip().lower()
        if facet and facet not in autonomy_mod.FACETS:
            print(f"[faraday] unknown facet {facet!r}", file=sys.stderr)
            return 2
        state = daemon_mod.load_state(cfg)
        state["focus"] = facet
        daemon_mod.save_state(cfg, state)
        result = {"ok": True, "focus": facet}
    else:
        from . import sprint as sprint_mod

        result = sprint_mod.maybe_run(cfg, daemon_mod.load_state(cfg), blocking=False)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok", True) else 1


def _node_files(directory: Path) -> list[dict[str, str]]:
    """Every regular file under a site directory, text or base64."""
    from .node import agent as agent_mod

    try:
        return agent_mod.collect_files(directory)
    except agent_mod.NodeError as exc:
        raise SystemExit(f"[faraday] {exc}") from exc


NODE_TOKEN_ENV = "FARADAY_NODE_TOKEN"


def _node_token_arg(args: argparse.Namespace) -> str:
    """A token the caller supplied: --token-file, then the environment, then argv.

    Argv still works so old scripts do not break, but it leaves the secret in
    shell history and in `ps`, so it warns.
    """
    token_file = str(getattr(args, "token_file", "") or "")
    if token_file:
        try:
            return Path(token_file).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SystemExit(f"[faraday] cannot read --token-file {token_file}: {exc}") from exc
    from_env = os.environ.get(NODE_TOKEN_ENV, "").strip()
    if from_env:
        return from_env
    argv_token = str(getattr(args, "token", "") or "")
    if argv_token:
        print(
            "[faraday] warning: --token on the command line lands in shell history and ps; "
            f"use --token-file or {NODE_TOKEN_ENV} instead",
            file=sys.stderr,
        )
    return argv_token


def _node_client(args: argparse.Namespace):
    from .node import hub as hub_mod
    from .node import identity as node_identity

    # A joined node remembers its hub and token, so no flag has to be retyped there.
    joined = node_identity.load_node_config()
    base = str(
        args.hub
        or os.environ.get("FARADAY_NODE_HUB")
        or joined.get("hub")
        or "http://127.0.0.1:8788"
    )
    # A joined node's token belongs to its hub; a token file in the same home is
    # the hub-side secret and must not shadow it.
    token = _node_token_arg(args) or str(joined.get("token") or "") or node_identity.read_token()
    if not token:
        raise SystemExit("[faraday] no node token: run `faraday node token` on the hub first")
    return hub_mod.HubClient(base, token)


def _node_target(client, args: argparse.Namespace) -> str:
    wanted = str(getattr(args, "node", "") or "").strip().lower()
    if wanted:
        return wanted
    names = [row.get("name") for row in client.nodes() if row.get("name")]
    if len(names) == 1:
        return str(names[0])
    raise SystemExit(
        "[faraday] choose a node with --node; connected: " + (", ".join(names) or "none")
    )


def cmd_node(cfg: dict, args: argparse.Namespace) -> int:
    """Install-side of a second machine: token, listen, join, serve, and work."""
    from .node import agent as agent_mod
    from .node import hub as hub_mod
    from .node import identity as node_identity

    action = args.action
    if action == "token":
        token = node_identity.ensure_token(rotate=bool(args.rotate))
        print(json.dumps({"ok": True, "token": token, "path": str(node_identity.token_path())}, indent=2))
        return 0

    if action == "issue":
        name = node_identity.clean_name(args.name)
        if not name:
            print("[faraday] --name <node> is required", file=sys.stderr)
            return 2
        token = node_identity.issue_node_token(name)
        print(json.dumps({"ok": True, "node_id": name, "token": token}, indent=2))
        return 0

    if action == "listen":
        # Loopback unless the owner names an interface: the hub is plain HTTP.
        host = str(args.host or "127.0.0.1")
        port = int(args.port or node_identity.DEFAULT_PORT)
        server = hub_mod.HubServer(host=host, port=port)
        try:
            bound_host, bound_port = server.start()
        except OSError as exc:
            print(f"[faraday] cannot listen on {host}:{port} ({exc})", file=sys.stderr)
            return 1
        print(
            f"[faraday] node hub listening on {bound_host}:{bound_port}\n"
            f"  addresses: {', '.join(node_identity.urls_for(bound_port))}\n"
            f"  token:     {node_identity.token_path()} (owner token; stays on this machine)\n"
            "  on the Mac: faraday node join --hub <address> --name mac   (prompts for the token;\n"
            "             it is exchanged for a token that can only act as that node)\n"
            "             faraday node serve\n"
            "  a node on another machine needs --host <tailscale or LAN address> here",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n[faraday] node hub stopped", flush=True)
        finally:
            server.close()
        return 0

    if action == "join":
        if not args.hub:
            print("[faraday] --hub is required, for example http://192.168.1.20:8788", file=sys.stderr)
            return 2
        token = _node_token_arg(args)
        if not token:
            import getpass

            token = getpass.getpass("faraday node token: ").strip()
        if not token:
            print("[faraday] a node needs the hub token", file=sys.stderr)
            return 2
        name = node_identity.clean_name(args.name, node_identity.default_node_name())
        hub_url = str(args.hub).rstrip("/")
        # The owner token is exchanged for one that can only act as this node,
        # so the token that can enqueue deploys never lands on the node's disk.
        client = hub_mod.HubClient(hub_url, token)
        try:
            node_token = str(client.issue(name).get("token") or "")
        except hub_mod.HubError as exc:
            if getattr(exc, "status", None) != 403:
                print(
                    f"[faraday] cannot reach the hub to exchange the token ({exc}); nothing saved. "
                    "Re-run join when `faraday node listen` is up.",
                    file=sys.stderr,
                )
                return 1
            # Not the owner token: accept it only if it was issued for this node.
            try:
                who = client.whoami()
            except hub_mod.HubError as whoami_exc:
                print(f"[faraday] the hub refused the token: {whoami_exc}", file=sys.stderr)
                return 1
            if who.get("role") != "node" or who.get("node_id") != name:
                print(
                    f"[faraday] that token was issued for node {who.get('node_id')!r}, not {name!r}",
                    file=sys.stderr,
                )
                return 1
            node_token = token
        if not node_token:
            print("[faraday] the hub did not issue a node token", file=sys.stderr)
            return 1
        record = {
            "hub": hub_url,
            "token": node_token,
            "name": name,
            "joined_at": node_identity.now(),
        }
        target = node_identity.save_node_config(record)
        reachable = True
        print(
            json.dumps(
                {
                    "ok": True,
                    "name": name,
                    "hub": record["hub"],
                    "config": str(target),
                    "hub_reachable": reachable,
                    "next": "faraday node serve",
                },
                indent=2,
            )
        )
        return 0

    if action == "serve":
        stored = node_identity.load_node_config()
        hub_url = str(args.hub or stored.get("hub") or os.environ.get("FARADAY_NODE_HUB") or "")
        token = _node_token_arg(args) or str(stored.get("token") or "") or node_identity.read_token()
        name = str(args.name or stored.get("name") or "")
        if not hub_url or not token:
            print(
                "[faraday] no hub yet: run `faraday node join --hub <url>` first",
                file=sys.stderr,
            )
            return 2
        node = agent_mod.Agent(hub_url, token, name=name or None)
        try:
            record = node.register()
        except Exception as exc:  # noqa: BLE001 - the loop retries after this
            print(f"[faraday] the hub is not reachable yet ({exc}); retrying in the loop", file=sys.stderr)
            record = {}
        print(
            f"[faraday] node {node.name} → {hub_url}\n"
            f"  platform {platform.system()} {platform.machine()} · python {platform.python_version()}\n"
            "  Ctrl+C stops serving; sites keep running until `faraday node stop`",
            flush=True,
        )
        if record:
            print(json.dumps(record.get("node") or record, indent=2), flush=True)
        if args.once:
            try:
                if node.registered is None:
                    node.register()
                node.poll_once()
            except Exception as exc:  # noqa: BLE001
                print(f"[faraday] {exc}", file=sys.stderr)
                return 1
            return 0
        try:
            node.run(on_error=lambda message: print(f"[faraday] {message}", file=sys.stderr))
        except KeyboardInterrupt:
            print("\n[faraday] node stopped", flush=True)
        return 0

    # Argument mistakes answer before any network call does.
    if action == "deploy" and not args.site:
        print("[faraday] --site <directory> is required", file=sys.stderr)
        return 2
    if action == "stop" and not args.name:
        print("[faraday] --name <site> is required", file=sys.stderr)
        return 2

    client = _node_client(args)
    try:
        if action == "list":
            try:
                rows = client.nodes()
            except hub_mod.HubError as exc:
                rows = list(node_identity.load_registry().get("nodes", {}).values())
                print(f"[faraday] the hub is not answering ({exc}); showing the last registry", file=sys.stderr)
            print(json.dumps({"ok": True, "nodes": rows}, indent=2, default=str))
            return 0
        target = _node_target(client, args)
        if action == "ping":
            result = client.run(target, "ping", timeout=float(args.wait))
        elif action == "sites":
            result = client.run(target, "sites", timeout=float(args.wait))
        elif action == "deploy":
            directory = Path(args.site).expanduser().resolve()
            site_name = node_identity.clean_name(args.name, directory.name)
            files = _node_files(directory)
            result = client.run(
                target,
                "deploy",
                {"site": site_name, "files": files, "bind": args.bind},
                timeout=max(float(args.wait), 120.0),
            )
            result["site"] = result.get("site") or site_name
        else:  # stop
            result = client.run(target, "stop", {"site": args.name}, timeout=float(args.wait))
        print(json.dumps({"ok": True, "node": target, **result}, indent=2, default=str))
        return 0
    except (hub_mod.HubError, agent_mod.NodeError) as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1


def cmd_connectors(cfg: dict, args: argparse.Namespace) -> int:
    from . import connectors as connectors_mod

    try:
        if args.action == "install":
            result = connectors_mod.install(args.id)
        elif args.action == "add":
            result = connectors_mod.add(
                args.id,
                command=args.command_prog,
                args=args.connector_args,
                needs=args.connector_env,
                summary=args.summary,
                url=args.url,
            )
        elif args.action == "remove":
            result = connectors_mod.remove(args.id)
        elif args.action == "enable":
            from .workbench.mcp import McpManager

            manager = McpManager()
            try:
                result = connectors_mod.enable(args.id, manager)
            finally:
                manager.close()
        elif args.action == "disable":
            result = connectors_mod.disable(args.id)
        else:
            result = {
                "ok": True,
                "rows": connectors_mod.rows(),
                "owner_file_error": connectors_mod.owner_file_error(),
            }
    except connectors_mod.ConnectorError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


def _print_market(result: dict, action: str) -> None:
    if action == "status":
        print(f"{'SKILL':<24} {'TOOL':<12} STATE")
        for row in result.get("rows", []):
            print(f"{row['skill']:<24} {row['tool']:<12} {row['state']}")
        return
    if action in ("list", "found"):
        skills = result.get("skills", [])
        if not skills:
            print("(none)")
            return
        for skill in skills:
            if skill.get("changed"):
                state = "changed"
            elif skill.get("enabled"):
                state = "enabled"
            else:
                state = "disabled"
            print(
                f"{skill.get('name', '?'):<24} {skill.get('source', ''):<8} "
                f"{state:<9} {skill.get('path', '')}"
            )
        return
    if action == "scan":
        print(result.get("note", ""))
        for warning in result.get("warnings", []):
            print(warning)
        return
    if action == "catalog":
        for entry in result.get("entries", []):
            print(f"{entry.get('id', '?')}  {entry.get('license', '')}  {entry.get('commit', '')}")
            print(f"  {entry.get('source_url', '')}")
            print(f"  {entry.get('command', entry.get('error', ''))}")
        return
    print(json.dumps(result, indent=2, default=str))


def cmd_market(cfg: dict, args: argparse.Namespace) -> int:
    from pathlib import Path

    from . import market as market_mod

    action = args.action
    home = Path.home()
    if action in ("scan", "install") and not args.target:
        print(f"[faraday] market {action} needs a path", file=sys.stderr)
        return 2
    if action in ("enable", "approve", "disable", "remove", "share", "unshare") and not args.target:
        print(f"[faraday] market {action} needs a skill name", file=sys.stderr)
        return 2
    if action in ("share", "unshare") and not args.to.strip():
        print(f"[faraday] market {action} needs --to", file=sys.stderr)
        return 2

    if action == "list":
        result = {"ok": True, "skills": market_mod.installed()}
    elif action == "found":
        result = {"ok": True, "skills": market_mod.discover(home)}
    elif action == "scan":
        result = {
            "ok": True,
            "path": str(Path(args.target).expanduser()),
            "warnings": market_mod.scan(args.target),
            "note": market_mod.SCAN_NOTE,
        }
    elif action == "install":
        result = market_mod.install(args.target, home=home)
    elif action == "enable":
        result = market_mod.enable(args.target)
    elif action == "approve":
        result = market_mod.approve(args.target)
    elif action == "disable":
        result = market_mod.disable(args.target)
    elif action == "remove":
        result = market_mod.remove(args.target)
    elif action == "share":
        result = market_mod.share(args.target, args.to)
    elif action == "unshare":
        result = market_mod.unshare(args.target, args.to)
    elif action == "status":
        result = {"ok": True, "rows": market_mod.status()}
    else:
        result = market_mod.catalog()

    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        _print_market(result, action)
    if result.get("status") == 404:
        return 2
    return 0 if result.get("ok") else 1


def cmd_skills(cfg: dict, args: argparse.Namespace) -> int:
    from . import paths as paths_mod
    from . import skills as skills_mod

    if args.action == "show":
        skill = skills_mod.find(cfg, args.name)
        if skill is None:
            print(f"[faraday] no skill {args.name!r}", file=sys.stderr)
            return 2
        result = skill.as_dict(body=True)
    elif args.action == "search":
        query = args.query or args.name
        result = {"ok": True, "query": query, "rows": [s.as_dict() for s in skills_mod.search(cfg, query)]}
    elif args.action == "import":
        result = skills_mod.import_tree(
            args.source, args.dest or str(paths_mod.skills_dir()), overwrite=args.overwrite
        )
    else:
        report = skills_mod.report(cfg)
        report["rows"] = [s.as_dict() for s in skills_mod.list_skills(cfg)]
        result = {"ok": True, **report}
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok", True) else 1


_COMMANDS = {
    "dashboard": cmd_dashboard,
    "workbench": cmd_workbench,
    "app": cmd_app,
    "cadence": cmd_cadence,
    "connectors": cmd_connectors,
    "market": cmd_market,
    "node": cmd_node,
    "skills": cmd_skills,
    "control": cmd_control,
    "repl": cmd_repl,
    "acp": cmd_acp,
    "run": cmd_run,
    "plan": cmd_plan,
    "plugins": cmd_plugins,
    "doctor": cmd_doctor,
    "init": cmd_init,
    "models": cmd_models,
    "site": cmd_site,
    "ext": cmd_ext,
    "eye": cmd_eye,
    "units": cmd_units,
    "auth": cmd_auth,
    "weekly": cmd_weekly,
    "drive": cmd_drive,
    "actions": cmd_actions,
    "check": cmd_check,
    "bootcheck": cmd_bootcheck,
    "ok": cmd_ok,
    "supervise": cmd_supervise,
    "notify-test": cmd_notify_test,
    "brief": cmd_brief,
    "backup": cmd_backup,
    "agents": cmd_agents,
    "refresh": cmd_refresh,
    "retention": cmd_retention,
    "reflect": cmd_reflect,
    "memory": cmd_memory,
    "connect": cmd_connect,
    "gpu": cmd_gpu,
    "review": cmd_review,
    "rollback": cmd_rollback,
    "learn": cmd_learn,
    "offload": cmd_offload,
    "needs-owner": cmd_needs_owner,
    "telegram": cmd_telegram,
    "queue": cmd_queue,
    "self-build": cmd_self_build,
    "nightshift": cmd_nightshift,
    "mission": cmd_mission,
    "autonomy": cmd_autonomy,
    "daemon": cmd_daemon,
    "goals": cmd_goals,
    "improve": cmd_improve,
    "outbox": cmd_outbox,
    "google": cmd_google,
    "accounts": cmd_accounts,
    "sprint": cmd_sprint,
    "watch": cmd_watch,
    "watchman": cmd_watchman,
    "pulse": cmd_pulse,
    "benchmark": cmd_benchmark,
    "probe": cmd_probe,
    "desktop": cmd_desktop,
    "completion": cmd_completion,
    "version": cmd_version,
    "help": cmd_help,
}


def _rewrite_dir_shortcut(argv: list[str]) -> list[str]:
    """Turn `faraday <dir> ...` into `faraday app --project <dir> ...`."""
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("--config", "--color"):
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        if tok in _COMMANDS or tok == "repl":
            return argv
        candidate = Path(tok).expanduser()
        if candidate.is_dir():
            resolved = str(candidate.resolve())
            return [*argv[:idx], "app", "--project", resolved, *argv[idx + 1 :]]
        return argv
    return argv


def main(argv: list[str] | None = None) -> int:
    argv_list = _rewrite_dir_shortcut(list(sys.argv[1:] if argv is None else argv))
    # Settle colour before argparse can print help, and before --help exits.
    color_mod.configure(*color_mod.from_argv(argv_list))
    parser = build_parser()
    args = parser.parse_args(argv_list)
    cfg = None
    if args.command is None:
        try:
            cfg = config_mod.load(args.config)
        except config_mod.ConfigError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
        command = "app" if config_mod.get(cfg, "ui", "default") == "app" else "repl"
        args = parser.parse_args([*argv_list, command])
    verbosity_mod.configure(args.quiet, args.verbose)
    verbosity_mod.detail(
        f"[faraday] command={args.command} color={color_mod.mode()} "
        f"config={args.config or 'default'}"
    )
    if args.command in ("version", "completion", "help", "doctor", "models", "init"):
        # Packaging metadata, the parser's own scripts and its help are not
        # operator duties: none reads config or secrets, so an installed copy
        # answers anywhere.
        return _COMMANDS[args.command]({}, args)
    if cfg is None:
        try:
            cfg = config_mod.load(args.config)
        except config_mod.ConfigError as exc:
            print(f"[faraday] {exc}", file=sys.stderr)
            return 1
    return _COMMANDS[args.command](cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
