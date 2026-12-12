"""Upkeep commands: nightshift, agents, memory, offload, backup, rollback, desktop, site, units, watch."""
from __future__ import annotations

import argparse
import contextlib
import json
import signal
import subprocess
import sys
from pathlib import Path

from . import active_agents as active_agents_mod
from . import agents as agents_mod
from . import config as config_mod
from . import desktop as desktop_mod
from . import desktop_probe as desktop_probe_mod
from . import knowledge as knowledge_mod
from . import offload as offload_mod
from . import watchlog as watchlog_mod
from .backup import (
    BackupError,
    create_state_snapshot,
    drill_state_snapshot,
    latest_state_snapshot,
    snapshot,
    verify_state_snapshot,
)
from .cli_connections import (
    _any_drift,
    _planned_state,
    _print_rows,
    _split_targets,
)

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


def cmd_memory(cfg: dict, args: argparse.Namespace) -> int:
    if not cfg:
        cfg = config_mod.load()
    if args.clean:
        from . import cloud_memory

        report = cloud_memory.refresh(cfg, knowledge_mod.database_path(), limit=None)
        print(json.dumps(report, indent=2))
        return 1 if report.get("error") else 0
    if args.trust:
        from . import cloud_memory

        report = cloud_memory.status(cfg, knowledge_mod.database_path())
        print(json.dumps(report, indent=2))
        return 0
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


def cmd_offload(cfg: dict, args: argparse.Namespace) -> int:
    if args.scoreboard:
        print(json.dumps(offload_mod.scoreboard(cfg, days=args.days), indent=2))
        return 0
    if getattr(args, "prove_review", None):
        from . import offload_review as review_mod

        try:
            result = review_mod.prove(cfg, args.prove_review)
        except review_mod.OffloadError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if result["ok"]:
            print(f"review state for {args.prove_review}: proved")
            return 0
        print(f"review state for {args.prove_review}: not proved: {result['detail']}")
        return 1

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
