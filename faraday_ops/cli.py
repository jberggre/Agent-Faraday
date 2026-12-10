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

import argparse
import contextlib
import io
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .app_launcher import APP_PATH, open_app
from .cli_connections import (
    cmd_accounts,
    cmd_acp,
    cmd_connect,
    cmd_connectors,
    cmd_google,
    cmd_market,
    cmd_node,
    cmd_outbox,
)
from .cli_plugins import cmd_plugins
from .cli_parsers import (
    add_accounts_parser,
    add_desktop_parser,
    add_extensions_parser,
    add_health_parser,
    add_learning_parser,
    add_ops_parser,
    add_plan_parser,
    add_setup_parser,
    add_store_parser,
    add_system_parser,
    add_worker_parser,
)
from .cli_upkeep import (
    cmd_agents,
    cmd_backup,
    cmd_desktop,
    cmd_memory,
    cmd_nightshift,
    cmd_offload,
    cmd_rollback,
    cmd_site,
    cmd_units,
    cmd_watch,
    _site_backup,  # noqa: F401 - tests use cli._site_backup
)
from . import active_agents as active_agents_mod  # noqa: F401 - tests patch cli.active_agents_mod
from . import agents as agents_mod  # noqa: F401 - tests patch cli.agents_mod
from . import authwatch as authwatch_mod
from . import benchmark as benchmark_mod
from . import budget as budget_mod
from . import color as color_mod
from . import completion as completion_mod
from . import config as config_mod
from . import daemon as daemon_mod
from . import desktop as desktop_mod  # noqa: F401 - tests patch cli.desktop_mod
from . import desktop_probe as desktop_probe_mod  # noqa: F401 - tests patch cli.desktop_probe_mod
from .eye import run as eye_run
from . import goals as goals_mod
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
from . import init_wizard
from . import knowledge as knowledge_mod  # noqa: F401 - tests patch cli.knowledge_mod
from . import needs_owner as needs_owner_mod
from . import offload as offload_mod  # noqa: F401 - tests patch cli.offload_mod
from . import reflect as reflect_mod
from . import refresh as refresh_mod
from . import retention as retention_mod
from . import sprint as sprint_mod
from . import telemetry as telemetry_mod
from . import verbosity as verbosity_mod
from . import watchlog as watchlog_mod  # noqa: F401 - tests patch cli.watchlog_mod
from . import watchman as watchman_mod
from . import work_queue as work_queue_mod
from . import worker as worker_mod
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
from . import plugin_commands as plugin_commands_mod
from .tunnel import TunnelConfig, TunnelSupervisor


Ledger = None
OrderBook = None
SiteSupervisor = None
money = None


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
    if (supervisor_cls := SiteSupervisor or next(iter(plugin_api.active().site_supervisors.values()), None)) is None:
        return 0
    from . import paths
    from .watchdog_latch import WatchdogLatch

    notifier = build_notifier(cfg)
    # The latch owns the one-alert/one-recovery contract. Passing the notifier
    # to the supervisors as well would send a second message for the same edge.
    try:
        site_cfg = config_mod.site_config(cfg)
    except config_mod.ConfigError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    supervisor = supervisor_cls(site_cfg, notifier=None)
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
    findings = run_checks(config_mod.health_specs(cfg))
    builder = next(iter(plugin_api.active().brief_builders.values()), None)
    if builder is not None:
        text = builder(cfg=cfg, persona=args.persona, findings=findings)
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
    "nightshift",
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
    "actions",
    "completion",
    "version",
    "help",
]


def _restore_command_order(sub: argparse._SubParsersAction) -> None:
    """Keep the historic help order when the shop parsers register later."""
    order = list(_COMMAND_ORDER)
    for group in plugin_api.active().cli_groups.values():
        for name, after in group.order_after.items():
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
    for group in plugin_api.active().cli_groups.values():
        group.register(sub, _COMMANDS)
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
            backend=str(getattr(args, "backend", "ollama") or "ollama"),
            base_url=getattr(args, "base_url", None),
        )
    except probe_mod.ProbeError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    report["saved"] = str(probe_mod.save(cfg, report, directory=args.out))
    print(json.dumps(report, indent=2, default=str))
    if args.markdown:
        print("\n" + probe_mod.markdown(report))
    return 0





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
    from . import plan_gates, planrun

    try:
        results = planrun.run_plan(
            Path(args.plan), Path(args.workspace),
            until=args.until, tries=args.tries,
            runner=planrun.headless_runner(cfg), commit=planrun.git_commit,
            gates=plan_gates.default_gates, precheck=plan_gates.default_precheck, check=plan_gates.default_check,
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
    from . import autonomy as autonomy_mod, daemon as daemon_mod

    autonomy_mod._ensure_shop()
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


NODE_TOKEN_ENV = "FARADAY_NODE_TOKEN"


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
    "nightshift": cmd_nightshift,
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
_CORE_COMMANDS: frozenset[str] = frozenset(_COMMANDS)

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
    raw = list(sys.argv[1:] if argv is None else argv)
    code = plugin_commands_mod.dispatch_argv(raw, _COMMANDS)
    if code is not None:
        return code
    argv_list = _rewrite_dir_shortcut(raw)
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
