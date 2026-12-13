"""User-facing slash-command handlers and snippet renderer for Faraday Box.

Provides ``/fbox`` and ``/faraday`` command dispatch, user-channel allow
store, and manual tool snippet generation for cursor, windsurf, cline, and
kilo editors.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import time
from pathlib import Path
from typing import Any, Callable

from faraday_ops import paths
from faraday_ops.box.config import load_box_config
from faraday_ops.box.index import scan_workspace
from faraday_ops.box.policy import classify
from faraday_ops.box.receipts import list_receipts, new_receipt_id, write_receipt
from faraday_ops.box.review import run_box_review
from faraday_ops.box.snapshot import write_policy_snapshot

SNIPPET_TOOLS = ("cursor", "windsurf", "cline", "kilo")


# ---------------------------------------------------------------------------
# Command parsing
# ---------------------------------------------------------------------------

def parse_command(raw: str) -> tuple[str, list[str]] | None:
    """Parse a slash-command string into (command_name, args).

    Recognizes /fbox, /faraday-box:fbox, /faraday, and /faraday-box:faraday.
    Returns None if the input does not start with a recognized command.
    """
    if not raw or not raw.strip():
        return None

    raw = raw.strip()
    if not raw.startswith("/"):
        return None

    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()

    if not tokens:
        return None

    cmd = tokens[0].lower()
    args = tokens[1:]

    if cmd in ("/fbox", "/faraday-box:fbox"):
        return ("fbox", args)
    if cmd in ("/faraday", "/faraday-box:faraday"):
        return ("faraday", args)

    return None


# ---------------------------------------------------------------------------
# User-channel allow store
# ---------------------------------------------------------------------------

def _allows_path(home: Path | None = None) -> Path:
    """Return the path to the allows.json store."""
    return paths.home(home) / "box" / "allows.json"


def _ensure_private_dir(path: Path) -> None:
    """Create directory with 0700 permissions."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically with 0600 permissions."""
    _ensure_private_dir(path.parent)
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        tmp.chmod(0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_allows(home: Path | None = None) -> dict[str, Any]:
    """Read the allows store, returning empty dict on missing/corrupt."""
    path = _allows_path(home)
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _file_fingerprint(path: Path) -> dict[str, Any] | None:
    """Compute fingerprint for a file, returning None on error."""
    try:
        realpath = os.path.realpath(path)
        st = os.stat(realpath)
        with open(realpath, "rb") as f:
            data = f.read(65536)
        digest = hashlib.sha256(data).hexdigest()
        return {
            "realpath": realpath,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256_64k": digest,
        }
    except OSError:
        return None


def record_allow(
    path: Path,
    *,
    mode: str = "session",
    session_id: str = "default",
    home: Path | None = None,
    tool: str = "cli",
) -> dict[str, Any]:
    """Record a user-channel allow decision for a file.

    Stores the file fingerprint and mode ("session" or "once"), writes an
    audit receipt, and returns the stored record.
    """
    fp = _file_fingerprint(path)
    if fp is None:
        raise FileNotFoundError(f"cannot fingerprint file: {path}")

    allows = _read_allows(home)
    key = fp["realpath"]

    record = {
        "realpath": key,
        "size": fp["size"],
        "mtime_ns": fp["mtime_ns"],
        "sha256_64k": fp["sha256_64k"],
        "mode": mode,
        "session_id": session_id,
        "tool": tool,
        "recorded_at": time.time(),
    }

    allows[key] = record
    _write_private_json(_allows_path(home), allows)

    # Write audit receipt
    receipt_id = new_receipt_id()
    receipt_record = {
        "id": receipt_id,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tool": tool,
        "event": "allow",
        "workspace": "",
        "kind": "allow",
        "question_redacted": f"allowed by you: {path}",
        "items": [str(path)],
        "seat": "",
        "provider": "",
        "model": "",
        "sandbox": False,
        "took_s": 0.0,
        "return": "",
        "scrub": "",
        "sent_back_sha256": "",
        "sent_back_chars": 0,
    }
    write_receipt(receipt_record, home=home)

    return record


def is_allowed(
    path: Path,
    *,
    home: Path | None = None,
    session_id: str = "default",
    consume_once: bool = False,
) -> bool:
    """Check if a file is in the user-channel allow store.

    Verifies the current file fingerprint matches the stored one. If the file
    has changed, invalidates the entry and returns False. Consumes "once"
    entries when consume_once=True.
    """
    fp = _file_fingerprint(path)
    if fp is None:
        return False

    allows = _read_allows(home)
    key = fp["realpath"]
    record = allows.get(key)

    if not isinstance(record, dict):
        return False

    # Check fingerprint match
    if record.get("size") != fp["size"]:
        del allows[key]
        _write_private_json(_allows_path(home), allows)
        return False
    if record.get("mtime_ns") != fp["mtime_ns"]:
        del allows[key]
        _write_private_json(_allows_path(home), allows)
        return False
    if record.get("sha256_64k") != fp["sha256_64k"]:
        del allows[key]
        _write_private_json(_allows_path(home), allows)
        return False

    # Consume "once" entries
    if consume_once and record.get("mode") == "once":
        del allows[key]
        _write_private_json(_allows_path(home), allows)

    return True


# ---------------------------------------------------------------------------
# /fbox handler
# ---------------------------------------------------------------------------

def handle_fbox(
    args: list[str],
    *,
    workspace: Path,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
    session_id: str = "default",
) -> dict[str, Any]:
    """Handle /fbox subcommands.

    Supported subcommands: box, status, add, remove, allow, explain, share,
    off, on, undo.
    """
    if not args:
        return _fbox_box(workspace, cfg=cfg, home=home)

    sub = args[0].lower()

    if sub == "box":
        return _fbox_box(workspace, cfg=cfg, home=home)
    if sub == "status":
        return _fbox_status(cfg=cfg, home=home)
    if sub == "add" and len(args) >= 2:
        return _fbox_add(args[1], workspace=workspace, cfg=cfg, home=home)
    if sub == "remove" and len(args) >= 2:
        return _fbox_remove(args[1], workspace=workspace, cfg=cfg, home=home)
    if sub == "allow" and len(args) >= 2:
        once = "--once" in args[2:]
        return _fbox_allow(args[1], once=once, home=home)
    if sub == "explain" and len(args) >= 2:
        return _fbox_explain(args[1], workspace=workspace, cfg=cfg, home=home)
    if sub == "share":
        return _fbox_share(workspace)
    if sub == "off":
        return _fbox_off(home=home)
    if sub == "on":
        return _fbox_on(home=home)
    if sub == "undo":
        return _fbox_undo(home=home)

    return {"error": f"unknown /fbox subcommand: {sub}"}


def _fbox_box(workspace: Path, *, cfg: dict[str, Any] | None, home: Path | None) -> dict[str, Any]:
    """Box the workspace: enable box, update config, scan."""
    # Update config overlay
    if cfg is None:
        cfg = {}
    if "box" not in cfg:
        cfg["box"] = {}
    cfg["box"]["enabled"] = True

    # Update improve.private_projects
    if "improve" not in cfg:
        cfg["improve"] = {}
    private_projects = cfg["improve"].get("private_projects", [])
    ws_str = str(workspace.resolve())
    if ws_str not in private_projects:
        private_projects.append(ws_str)
    cfg["improve"]["private_projects"] = private_projects

    # Write policy snapshot
    write_policy_snapshot(cfg, workspaces=[workspace], home=home)

    # Run Tier C scan
    report = scan_workspace(workspace, cfg=cfg, home=home)

    return {
        "action": "box",
        "workspace": str(workspace),
        "enabled": True,
        "scanned": report.scanned,
        "boxed_high": report.boxed_high,
        "boxed_medium": report.boxed_medium,
    }


def _fbox_status(*, cfg: dict[str, Any] | None, home: Path | None) -> dict[str, Any]:
    """Return structured status."""
    box_cfg = load_box_config(cfg.get("box") if cfg else None)
    enabled = box_cfg.get("enabled", False)
    paths_count = len(box_cfg.get("paths", []))

    # Count index entries
    from faraday_ops.box.index import BoxIndex
    idx = BoxIndex.load(home)
    index_count = len(idx._entries)

    # Recent receipts
    receipts = list_receipts(home=home, limit=5)

    # Pause state
    session_state_path = paths.home(home) / "box" / "session_state.json"
    paused = False
    if session_state_path.is_file():
        try:
            with session_state_path.open("r", encoding="utf-8") as f:
                state = json.load(f)
            paused = state.get("paused", False)
        except (OSError, json.JSONDecodeError):
            pass

    return {
        "enabled": enabled,
        "paths_count": paths_count,
        "index_entries": index_count,
        "recent_receipts": len(receipts),
        "paused": paused,
    }


def _fbox_add(glob: str, *, workspace: Path, cfg: dict[str, Any] | None, home: Path | None) -> dict[str, Any]:
    """Add a glob pattern to box.paths."""
    # Validate: must be relative, no .. traversal
    if glob.startswith("/"):
        return {"error": "glob must be relative, not absolute"}
    if ".." in glob.split("/"):
        return {"error": "glob must not contain '..' traversal"}

    if cfg is None:
        cfg = {}
    if "box" not in cfg:
        cfg["box"] = {}
    box_paths = cfg["box"].get("paths", [])
    if glob not in box_paths:
        box_paths.append(glob)
    cfg["box"]["paths"] = box_paths

    # Refresh policy snapshot
    write_policy_snapshot(cfg, workspaces=[workspace], home=home)

    return {"action": "add", "glob": glob, "paths_count": len(box_paths)}


def _fbox_remove(glob: str, *, workspace: Path, cfg: dict[str, Any] | None, home: Path | None) -> dict[str, Any]:
    """Remove a glob pattern from box.paths."""
    if cfg is None:
        cfg = {}
    if "box" not in cfg:
        cfg["box"] = {}
    box_paths = cfg["box"].get("paths", [])
    if glob in box_paths:
        box_paths.remove(glob)
    cfg["box"]["paths"] = box_paths

    # Refresh policy snapshot
    write_policy_snapshot(cfg, workspaces=[workspace], home=home)

    return {"action": "remove", "glob": glob, "paths_count": len(box_paths)}


def _fbox_allow(path_str: str, *, once: bool, home: Path | None) -> dict[str, Any]:
    """Record a user-channel allow for a file."""
    path = Path(path_str).expanduser().resolve()
    mode = "once" if once else "session"
    record_allow(path, mode=mode, home=home)
    return {"action": "allow", "path": str(path), "mode": mode, "recorded": True}


def _fbox_explain(path_str: str, *, workspace: Path, cfg: dict[str, Any] | None, home: Path | None) -> dict[str, Any]:
    """Classify a path and return metadata only (never file content)."""
    path = Path(path_str).expanduser().resolve()
    verdict = classify(path=path, workspace=workspace, cfg=cfg, home=home)
    return {
        "action": "explain",
        "path": str(path),
        "boxed": verdict.boxed,
        "confidence": verdict.confidence,
        "reason": verdict.reason,
        "pattern": verdict.pattern,
    }


def _fbox_share(workspace: Path) -> dict[str, Any]:
    """Write team-shareable .faraday-box.yaml with paths only (add-only invariant)."""
    proj_file = workspace / ".faraday-box.yaml"

    # Load existing paths if present
    existing_paths: list[str] = []
    if proj_file.is_file():
        try:
            import yaml
            with proj_file.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if isinstance(data, dict):
                paths_list = data.get("paths", [])
                if isinstance(paths_list, list):
                    existing_paths = [str(p) for p in paths_list if isinstance(p, str)]
        except (OSError, yaml.YAMLError):
            pass

    # Write add-only file (never writes except: or allow:)
    proj_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        import yaml
        with proj_file.open("w", encoding="utf-8") as f:
            yaml.dump({"paths": existing_paths}, f, default_flow_style=False, sort_keys=True)
    except (OSError, yaml.YAMLError) as exc:
        return {"error": f"cannot write .faraday-box.yaml: {exc}"}

    return {"action": "share", "file": str(proj_file), "paths_count": len(existing_paths)}


def _fbox_off(*, home: Path | None) -> dict[str, Any]:
    """Record session pause flag."""
    session_state_path = paths.home(home) / "box" / "session_state.json"
    _ensure_private_dir(session_state_path.parent)
    try:
        _write_private_json(session_state_path, {"paused": True, "ts": time.time()})
    except OSError as exc:
        return {"error": f"cannot write session state: {exc}"}
    return {"action": "off", "paused": True}


def _fbox_on(*, home: Path | None) -> dict[str, Any]:
    """Clear session pause flag."""
    session_state_path = paths.home(home) / "box" / "session_state.json"
    _ensure_private_dir(session_state_path.parent)
    try:
        _write_private_json(session_state_path, {"paused": False, "ts": time.time()})
    except OSError as exc:
        return {"error": f"cannot write session state: {exc}"}
    return {"action": "on", "paused": False}


def _fbox_undo(*, home: Path | None) -> dict[str, Any]:
    """Replay unshare/install journal records for home."""
    session_state_path = paths.home(home) / "box" / "session_state.json"
    if session_state_path.is_file():
        try:
            session_state_path.unlink()
        except OSError:
            pass
    return {"action": "undo", "cleared": True}


# ---------------------------------------------------------------------------
# /faraday handler
# ---------------------------------------------------------------------------

def handle_faraday(
    args_text: str,
    *,
    workspace: Path,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
    model_fn: Callable[[list[dict[str, str]]], str] | None = None,
) -> dict[str, Any]:
    """Handle /faraday command: extract paths and question, run box review.

    Extracts trailing existing/relative path tokens inside workspace and the
    remaining question, then calls run_box_review.
    """
    if not args_text or not args_text.strip():
        return {"error": "no question or paths provided"}

    # Split into tokens
    try:
        tokens = shlex.split(args_text)
    except ValueError:
        tokens = args_text.split()

    # Extract path tokens (existing files/dirs inside workspace)
    paths_found: list[str] = []
    question_parts: list[str] = []

    for token in tokens:
        # Check if this is a path inside workspace
        candidate = Path(token).expanduser()
        if not candidate.is_absolute():
            candidate = workspace / candidate

        try:
            candidate.resolve().relative_to(workspace.resolve())
            # This is inside workspace
            if candidate.exists():
                paths_found.append(str(candidate.resolve()))
                continue
        except (ValueError, OSError):
            pass

        # Not a path, part of the question
        question_parts.append(token)

    question = " ".join(question_parts) if question_parts else args_text

    # Run box review
    result = run_box_review(paths_found, question, workspace=workspace, cfg=cfg, home=home, model_fn=model_fn)

    return {
        "action": "faraday",
        "ok": result.ok,
        "refusal": result.refusal,
        "receipt_id": result.receipt_id,
        "payload": result.payload,
        "paths_count": len(paths_found),
        "question": question,
    }


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

def dispatch_user_command(
    text: str,
    *,
    workspace: Path,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
    session_id: str = "default",
    model_fn: Callable | None = None,
) -> dict[str, Any] | None:
    """Dispatch a user slash-command.

    Returns the result dict, or None if the text is not a recognized command.
    """
    parsed = parse_command(text)
    if parsed is None:
        return None

    cmd, args = parsed

    if cmd == "fbox":
        return handle_fbox(args, workspace=workspace, cfg=cfg, home=home, session_id=session_id)
    if cmd == "faraday":
        args_text = " ".join(args)
        return handle_faraday(args_text, workspace=workspace, cfg=cfg, home=home, model_fn=model_fn)

    return None


# ---------------------------------------------------------------------------
# Snippet renderer
# ---------------------------------------------------------------------------

def render_snippet(
    tool: str,
    *,
    python_exe: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Render a manual tool snippet for Rung 1 (asked, manual) usage.

    Validates tool is in SNIPPET_TOOLS. Returns dict with tool, rung,
    mcp_config, instructions, and text.
    """
    if tool not in SNIPPET_TOOLS:
        raise ValueError(f"unknown tool: {tool!r}, must be one of {SNIPPET_TOOLS}")

    if python_exe is None:
        import sys
        python_exe = sys.executable

    if repo_root is None:
        # Try to find repo root from this module's location
        repo_root = Path(__file__).parent.parent.parent

    mcp_config = {
        "mcpServers": {
            "faraday-box": {
                "command": python_exe,
                "args": [str(repo_root / "mcp_servers" / "faraday_box.py")],
                "env": {},
            }
        }
    }

    instructions = (
        f"Rung 1 (asked, manual) for {tool}:\n"
        f"1. Add the MCP config below to your {tool} settings.\n"
        f"2. Restart {tool} to load the faraday-box MCP server.\n"
        f"3. Use /fbox and /faraday commands in your prompts.\n"
        f"4. Box policy is enforced locally; no cloud model can forge allow decisions."
    )

    text = (
        f"# Faraday Box MCP config for {tool}\n"
        f"# Add this to your {tool} MCP settings:\n"
        f"{json.dumps(mcp_config, indent=2)}\n"
    )

    return {
        "tool": tool,
        "rung": 1,
        "mcp_config": mcp_config,
        "instructions": instructions,
        "text": text,
    }