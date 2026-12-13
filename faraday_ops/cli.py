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
import sys
from pathlib import Path

from . import __version__
from . import authwatch as authwatch_mod  # noqa: F401 - re-export
from . import benchmark as benchmark_mod  # noqa: F401 - re-export
from . import budget as budget_mod  # noqa: F401 - re-export
from . import color as color_mod
from . import completion as completion_mod
from . import config as config_mod
from . import daemon as daemon_mod  # noqa: F401 - re-export
from . import goals as goals_mod  # noqa: F401 - re-export
from . import init_wizard  # noqa: F401 - re-export
from . import knowledge as knowledge_mod  # noqa: F401 - tests patch cli.knowledge_mod
from . import needs_owner as needs_owner_mod  # noqa: F401 - re-export
from . import plugin_api
from . import plugin_commands as plugin_commands_mod
from . import reflect as reflect_mod  # noqa: F401 - re-export
from . import refresh as refresh_mod  # noqa: F401 - re-export
from . import retention as retention_mod  # noqa: F401 - re-export
from . import sprint as sprint_mod  # noqa: F401 - re-export
from . import telemetry as telemetry_mod  # noqa: F401 - re-export
from . import verbosity as verbosity_mod
from . import watchman as watchman_mod  # noqa: F401 - re-export
from . import work_queue as work_queue_mod  # noqa: F401 - re-export
from . import worker as worker_mod  # noqa: F401 - re-export
from .app_launcher import APP_PATH, open_app  # noqa: F401 - tests patch cli.open_app
from .box_entry import cmd_box_entry
from .box_parsers import add_box_parser
from .cli_autonomy import (  # noqa: F401
    _agentic_benchmark,
    _improve_lessons,
    _improve_projects,
    _write_result,
    cmd_actions,
    cmd_autonomy,
    cmd_benchmark,
    cmd_cadence,
    cmd_daemon,
    cmd_goals,
    cmd_improve,
    cmd_probe,
    cmd_pulse,
    cmd_queue,
    cmd_skills,
    cmd_sprint,
    cmd_watchman,
    cmd_weekly,
)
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
from .cli_ops import (  # noqa: F401
    build_notifier,
    cmd_bootcheck,
    cmd_brief,
    cmd_check,
    cmd_gpu,
    cmd_learn,
    cmd_needs_owner,
    cmd_notify_test,
    cmd_ok,
    cmd_reflect,
    cmd_refresh,
    cmd_retention,
    cmd_review,
    cmd_supervise,
    cmd_telegram,
)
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
from .cli_plugins import cmd_plugins
from .cli_releases import add_releases_parser, cmd_releases
from .cli_roster import add_roster_parser, cmd_roster
from .cli_upkeep import (
    _site_backup,  # noqa: F401 - tests use cli._site_backup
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
)
from .cli_workbench import (  # noqa: F401
    WORKBENCH_DEFAULT_URL,
    _serve_local_workbench,
    _start_embedded_control,
    cmd_app,
    cmd_auth,
    cmd_control,
    cmd_dashboard,
    cmd_doctor,
    cmd_ext,
    cmd_eye,
    cmd_init,
    cmd_models,
    cmd_plan,
    cmd_repl,
    cmd_run,
    cmd_workbench,
    dashboard_answers,
    dashboard_url,
)
from .eye import run as eye_run  # noqa: F401 - re-export
from .health import Severity, run_checks, worst  # noqa: F401 - tests patch cli.run_checks
from .improve import apply as improve_apply_mod  # noqa: F401 - re-export
from .improve import cycle as improve_cycle_mod  # noqa: F401 - re-export
from .improve import lessons as improve_lessons_mod  # noqa: F401 - re-export
from .improve import report as improve_report_mod  # noqa: F401 - re-export
from .improve import scan as improve_scan_mod  # noqa: F401 - tests patch cli.improve_scan_mod
from .improve.store import (  # noqa: F401 - tests patch cli.OpportunityStore
    ApprovalError as ImproveApprovalError,
    OpportunityStore,
    StoreError as ImproveStoreError,
    TransitionError as ImproveTransitionError,
)
from .notify import (  # noqa: F401 - re-export
    AlertDispatcher,
    Notifier,
    NotifyError,
    RecordingNotifier,
    TelegramNotifier,
)
from .tunnel import TunnelConfig, TunnelSupervisor  # noqa: F401 - re-export

Ledger = None
OrderBook = None
SiteSupervisor = None
money = None
NODE_TOKEN_ENV = "FARADAY_NODE_TOKEN"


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
    "releases",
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
    "roster",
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
    add_roster_parser(sub)
    add_releases_parser(sub)
    add_box_parser(sub)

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
    "releases": cmd_releases,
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
    "roster": cmd_roster,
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
    "box": cmd_box_entry,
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
