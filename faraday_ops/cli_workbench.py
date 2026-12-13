"""Workbench, dashboard, app, control, eye, doctor, init, run, plan, repl and auth CLI handlers."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import authwatch as authwatch_mod
from . import config as config_mod
from . import init_wizard
from .app_launcher import APP_PATH, open_app
from .cli_ops import build_notifier
from .eye import run as eye_run

WORKBENCH_DEFAULT_URL = "http://127.0.0.1:8123/"


def _cli_mod() -> Any:
    return sys.modules.get("faraday_ops.cli")


def dashboard_url(cfg: dict, override: str | None = None) -> str:
    """The web workbench URL: the site origin plus `/faraday/`."""
    cmod = getattr(_cli_mod(), "config_mod", config_mod)
    if override:
        base = str(override).strip()
    else:
        base = str(cmod.get(cfg, "operator", "site", "url", default="") or "").strip()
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

    cmod = getattr(_cli_mod(), "config_mod", config_mod)
    eff_cfg = cfg
    if not isinstance(eff_cfg, dict) or not eff_cfg:
        try:
            eff_cfg = cmod.load(config_path)
        except cmod.ConfigError:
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
    app_path = getattr(_cli_mod(), "APP_PATH", APP_PATH)
    print(
        "[faraday] `faraday workbench` is retired; all screens now live in the App Dashboard (`faraday dashboard`).",
        file=sys.stderr,
    )
    return _serve_local_workbench(args, cfg=cfg, app_path=app_path, app_hash="#/dashboard")


def cmd_dashboard(cfg: dict, args: argparse.Namespace) -> int:
    """Serve the workbench web app here, or start the Textual plane with --textual.

    The default serves this repository's `web/workbench` bundle on loopback, so
    the command does not depend on the site mount in another checkout.
    `--url` keeps that mount as an alternative rather than a requirement.
    """
    facade = _cli_mod()
    answers_fn = getattr(facade, "dashboard_answers", dashboard_answers)
    app_path = getattr(facade, "APP_PATH", APP_PATH)

    if getattr(args, "textual", False):
        from .dashboard import app as dashboard_app

        return dashboard_app.run(cfg, resume_id=getattr(args, "resume", None))
    no_open = bool(getattr(args, "no_open", False))
    override = getattr(args, "url", None)
    if override:
        url = dashboard_url(cfg, override)
        reachable, detail = answers_fn(url)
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

    return _serve_local_workbench(args, cfg=cfg, app_path=app_path, app_hash="#/dashboard")


def cmd_app(cfg: dict, args: argparse.Namespace) -> int:
    """Serve this checkout's workbench and open its App, Live, or Node page."""
    facade = _cli_mod()
    opener_fn = getattr(facade, "open_app", open_app)
    app_path = getattr(facade, "APP_PATH", APP_PATH)

    node_mode = bool(getattr(args, "node", False))
    live_mode = bool(getattr(args, "live", False)) or node_mode
    return _serve_local_workbench(
        args,
        app_path="live.html" if live_mode else app_path,
        app_query="node=1" if node_mode else "",
        opener=opener_fn,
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
    from .learn import mark_offered, should_offer

    cmod = getattr(_cli_mod(), "config_mod", config_mod)
    # Dispatched before the config loads so a missing or broken config is a
    # reported failed check, not an exit before the doctor runs.
    try:
        cfg = cmod.load(args.config)
    except cmod.ConfigError as exc:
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
    notifier_fn = getattr(_cli_mod(), "build_notifier", build_notifier)
    if args.status:
        result = authwatch_mod.status(cfg)
    else:
        result = authwatch_mod.run(cfg, notifier=notifier_fn(cfg), notify=args.notify)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1
