"""Subcommand parser builders moved out of cli.py."""
from __future__ import annotations

import argparse

from . import completion as completion_mod
from . import config as config_mod
from . import desktop as desktop_mod
from . import knowledge as knowledge_mod
from .eye import run as eye_run
from .persona_names import canonical_persona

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
    brief.add_argument("--persona", default="nebula", type=canonical_persona, choices=["nebula", "sparky"])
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
    memory.add_argument("--persona", default="nebula", type=canonical_persona, choices=["nebula", "sparky"])
    memory.add_argument("--limit", type=int, default=10)
    memory.add_argument("--clean", action="store_true", help="clean memory for cloud seats now, with the local model")
    memory.add_argument("--trust", action="store_true", help="show each seat's memory trust and the cleaned copies")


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
    offload.add_argument(
        "--prove-review",
        metavar="NAME",
        default=None,
        help="prove the review state for NAME and exit",
    )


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
    probe.add_argument("--model", default=None, help="model tag or name, e.g. qwen4:35b-a3b (required unless --images)")
    probe.add_argument("--backend", choices=["ollama", "openai"], default="ollama", help="inference backend")
    probe.add_argument("--base-url", default=None, help="OpenAI-compatible base URL (for --backend openai)")
    probe.add_argument("--context", type=int, default=32768, help="num_ctx to load at")
    probe.add_argument("--trials", type=int, default=5, help="attempts per JSON schema and tool call")
    probe.add_argument("--think", choices=["on", "off"], default=None, help="reasoning, when the model has it")
    probe.add_argument("--smoke", action="store_true", help="one real turn per roster agent")
    probe.add_argument(
        "--images",
        action="store_true",
        help="ask every connected web helper for one picture instead; --model is not needed",
    )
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
        choices=("smart", "manual", "full_access", "yolo"),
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
        type=canonical_persona, choices=("off", "nebula", "sparky", "vesper", "bare"), default=None,
        help=(
            "art under the console: off, nebula, sparky, vesper or bare "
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
