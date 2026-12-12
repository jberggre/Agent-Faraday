"""Connection commands: node, accounts, google, connect, connectors, outbox, market, acp."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import google_read as google_read_mod
from .outbox import Outbox, OutboxError, transports as outbox_transports

NODE_TOKEN_ENV = "FARADAY_NODE_TOKEN"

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


def _any_drift(rows: list[dict]) -> bool:
    return any(row["state"] in ("stale", "missing", "refused") for row in rows)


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


def _node_client(args: argparse.Namespace):
    from .node import hub as hub_mod
    from .node import identity as node_identity

    # A joined node remembers its hub and token, so no flag has to be retyped there.
    joined = node_identity.load_node_config()
    base = str(
        args.hub
        or os.environ.get("FARADAY_NODE_HUB")
        or joined.get("hub")
        or node_identity.load_hub_url()
        or "http://127.0.0.1:8788"
    )
    # A joined node's token belongs to its hub; a token file in the same home is
    # the hub-side secret and must not shadow it.
    token = _node_token_arg(args) or str(joined.get("token") or "") or node_identity.read_token()
    if not token:
        raise SystemExit("[faraday] no node token: run `faraday node token` on the hub first")
    return hub_mod.HubClient(base, token)


def _node_files(directory: Path) -> list[dict[str, str]]:
    """Every regular file under a site directory, text or base64."""
    from .node import agent as agent_mod

    try:
        return agent_mod.collect_files(directory)
    except agent_mod.NodeError as exc:
        raise SystemExit(f"[faraday] {exc}") from exc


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


def _planned_state(current: str, path: Path) -> str:
    """What a write would do, from a `check` result."""
    if current == "ok":
        return "unchanged"
    return "updated" if path.exists() else "created"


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


def _print_rows(rows: list[dict]) -> None:
    for row in rows:
        detail = f" ({row['error']})" if row.get("error") else ""
        print(f"{row['target']}: {row['state']} {row['path']}{detail}")


def _split_targets(values: list[str] | None) -> list[str]:
    """Flatten repeated/comma-separated `--export` values, keeping order, dropping repeats."""
    names: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part and part not in names:
                names.append(part)
    return names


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
        connect_host = "127.0.0.1" if bound_host in ("", "0.0.0.0", "::") else bound_host
        node_identity.save_hub_url(f"http://{connect_host}:{bound_port}")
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
        elif action == "desktop":
            from .node import desktop_remote
            result = desktop_remote.request(
                client.base_url,
                client.token,
                target,
                str(args.desktop_action or "status"),
                args.desktop_args if hasattr(args, "desktop_args") else {},
                timeout=float(args.wait),
                capture_dir=Path(args.capture_dir) if hasattr(args, "capture_dir") and args.capture_dir else None,
            )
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
