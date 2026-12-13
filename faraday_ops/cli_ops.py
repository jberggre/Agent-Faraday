"""Operator health, supervision, notification, brief, reflect and GPU CLI handlers."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod
from . import goals as goals_mod
from . import needs_owner as needs_owner_mod
from . import plugin_api
from . import reflect as reflect_mod
from . import refresh as refresh_mod
from . import retention as retention_mod
from . import verbosity as verbosity_mod
from .health import Severity, run_checks, worst
from .improve import cycle as improve_cycle_mod
from .notify import (
    AlertDispatcher,
    Notifier,
    NotifyError,
    RecordingNotifier,
    TelegramNotifier,
)
from .tunnel import TunnelConfig, TunnelSupervisor


def _cli_mod() -> Any:
    return sys.modules.get("faraday_ops.cli")


def build_notifier(cfg: dict) -> Notifier:
    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    vmod = getattr(facade, "verbosity_mod", verbosity_mod)
    settings = cmod.telegram_settings(cfg)
    import os

    token = os.environ.get(settings["token_env"], "")
    chat = os.environ.get(settings["chat_env"], "")
    if token and chat:
        return TelegramNotifier(token, chat)
    vmod.info(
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
    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    checks_fn = getattr(facade, "run_checks", run_checks)
    notifier_fn = getattr(facade, "build_notifier", build_notifier)

    specs = cmod.health_specs(cfg)
    if not specs:
        print("[faraday] no health checks could be derived from config", file=sys.stderr)
        return 1
    findings = checks_fn(specs)

    notifier = notifier_fn(cfg)
    settings = cmod.telegram_settings(cfg)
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
    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    notifier_fn = getattr(facade, "build_notifier", build_notifier)
    site_sup = getattr(facade, "SiteSupervisor", None)

    if (supervisor_cls := site_sup or next(iter(plugin_api.active().site_supervisors.values()), None)) is None:
        return 0
    from . import paths
    from .watchdog_latch import WatchdogLatch

    notifier = notifier_fn(cfg)
    # The latch owns the one-alert/one-recovery contract. Passing the notifier
    # to the supervisors as well would send a second message for the same edge.
    try:
        site_cfg = cmod.site_config(cfg)
    except cmod.ConfigError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    supervisor = supervisor_cls(site_cfg, notifier=None)
    latch = WatchdogLatch(paths.state_file("watchdog-latch.json"), notifier)
    interval = float(cmod.get(cfg, "operator", "health_interval_s", default=60) or 60)

    tunnel_cfg_raw = cmod.get(cfg, "operator", "tunnel")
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
                f"Faraday: {cmod.SITE_LABEL} restarted — {site_result.detail}"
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
    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    notifier_fn = getattr(facade, "build_notifier", build_notifier)

    notifier = notifier_fn(cfg)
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
        settings = cmod.telegram_settings(cfg)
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
    from .brief import build_brief

    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    vmod = getattr(facade, "verbosity_mod", verbosity_mod)
    checks_fn = getattr(facade, "run_checks", run_checks)
    notifier_fn = getattr(facade, "build_notifier", build_notifier)

    findings = checks_fn(cmod.health_specs(cfg))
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
        notifier_fn(cfg).send(text)
        sent = True
        vmod.info("[faraday] brief sent")
    if args.json:
        print(json.dumps({"persona": args.persona, "text": text, "sent": sent}, indent=2))
    return 0


def cmd_refresh(cfg: dict, args: argparse.Namespace) -> int:
    cmod = getattr(_cli_mod(), "config_mod", config_mod)
    report = refresh_mod.run(
        goals_source=goals_mod.goals_path(cfg),
        goals_backup_dir=cmod.data_dir(cfg) / "goals-backup",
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
    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    vmod = getattr(facade, "verbosity_mod", verbosity_mod)
    try:
        result = reflect_mod.run(cfg, dry_run=args.dry_run, since_hours=args.since_hours)
    except (reflect_mod.ReflectionError, cmod.ConfigError) as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        print(result.get("prompt") or "")
        vmod.info(
            f"[faraday] {result.get('reason')} ({result['failures']} failure(s) in window)"
        )
        return 0
    if cmod.get(cfg, "improve", "enabled", default=False) is True:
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
