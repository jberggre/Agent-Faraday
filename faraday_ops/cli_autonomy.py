"""Autonomous loop, queue, daemon, improve, sprint, benchmark, probe and skills CLI handlers."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import benchmark as benchmark_mod
from . import config as config_mod
from . import daemon as daemon_mod
from . import goals as goals_mod
from . import sprint as sprint_mod
from . import telemetry as telemetry_mod
from . import watchman as watchman_mod
from . import work_queue as work_queue_mod
from . import worker as worker_mod
from .cli_ops import build_notifier
from .improve import apply as improve_apply_mod
from .improve import cycle as improve_cycle_mod
from .improve import lessons as improve_lessons_mod
from .improve import report as improve_report_mod
from .improve import scan as improve_scan_mod
from .improve.store import (
    ApprovalError as ImproveApprovalError,
    OpportunityStore,
    StoreError as ImproveStoreError,
    TransitionError as ImproveTransitionError,
)
from .notify import NotifyError


def _cli_mod() -> Any:
    return sys.modules.get("faraday_ops.cli")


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

    cmod = getattr(_cli_mod(), "config_mod", config_mod)
    configured_private = cmod.get(cfg, "improve", "private_projects", default=[]) or []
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
    own = entry(cmod.REPO_ROOT, cmod.get(cfg, "improve", "faraday_weight", default=1))
    found.setdefault(own["path"], own)
    return list(found.values())


def _improve_lessons(cfg: dict, args: argparse.Namespace) -> int:
    cmod = getattr(_cli_mod(), "config_mod", config_mod)
    store = improve_lessons_mod.LessonStore(cmod.data_dir(cfg) / "improve-lessons.db")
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
    facade = _cli_mod()
    cmod = getattr(facade, "config_mod", config_mod)
    scan_mod = getattr(facade, "improve_scan_mod", improve_scan_mod)
    store_cls = getattr(facade, "OpportunityStore", OpportunityStore)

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
            report = scan_mod.scan(cfg, projects)
            if not args.dry_run:
                store = store_cls(cmod.data_dir(cfg) / "improve.db")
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
            store = store_cls(cmod.data_dir(cfg) / "improve.db")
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
    notifier_fn = getattr(_cli_mod(), "build_notifier", build_notifier)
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
        notifier = notifier_fn(cfg)
        try:
            notifier.send(text)
        except NotifyError as exc:
            print(f"[faraday] notify failed: {exc}", file=sys.stderr)
    return 1 if int(report["counts"].get("critical") or 0) else 0


def cmd_pulse(cfg: dict, args: argparse.Namespace) -> int:
    notifier_fn = getattr(_cli_mod(), "build_notifier", build_notifier)
    payload = telemetry_mod.build(cfg, kind=args.kind)
    if args.send and payload.get("text"):
        payload["delivery"] = telemetry_mod.deliver(cfg, payload["text"], notifier=notifier_fn(cfg))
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

    if getattr(args, "images", False):
        return _probe_images(cfg, args)
    if not args.model:
        print("[faraday] probe needs --model, or --images to ask the web helpers", file=sys.stderr)
        return 1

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


def _probe_images(cfg: dict, args: argparse.Namespace) -> int:
    """One picture from each connected web helper: the only thing that proves the path draws."""
    from . import probe_images
    from . import probe as probe_mod

    report = probe_images.run(["gemini_web", "copilot_web"])
    report["saved"] = str(probe_mod.save(cfg, report, directory=args.out))
    print(json.dumps(report, indent=2, default=str))
    if args.markdown:
        print("\n" + probe_images.markdown(report))
    return 0 if report["ok"] else 1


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
