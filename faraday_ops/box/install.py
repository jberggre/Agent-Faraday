"""Faraday Box install/uninstall/doctor/profile commands."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml

from faraday_ops import paths
from faraday_ops.box.config import BoxConfigError, load_box_config, validate_box_config
from faraday_ops.box.review import resolve_local_private_seat
from faraday_ops.box.shim import classify_path, load_snapshot
from faraday_ops.box.snapshot import write_policy_snapshot
from faraday_ops import everywhere


@dataclass(frozen=True)
class InstallAction:
    """One planned or completed install action."""
    tool: str
    path: Path
    kind: str  # "hooks" | "mcp" | "skills" | "config" | "snapshot"
    summary: str
    existed: bool


PROFILES: dict[str, dict[str, Any]] = {
    "strict": {
        "box": {
            "enabled": True,
            "content_scan": True,
            "scan_secrets": True,
            "ask_on_medium": True,
            "eager_review": True,
            "allow_unsandboxed": False,
        }
    },
    "balanced": {
        "box": {
            "enabled": True,
            "content_scan": True,
            "scan_secrets": True,
            "ask_on_medium": True,
            "eager_review": False,
            "allow_unsandboxed": False,
        }
    },
    "audit": {
        "box": {
            "enabled": True,
            "content_scan": False,
            "scan_secrets": False,
            "ask_on_medium": False,
            "eager_review": False,
            "allow_unsandboxed": True,
        }
    },
}


def _resolve_home(user_home: Path | None = None) -> Path:
    """Resolve user home directory."""
    if user_home is not None:
        return Path(user_home).expanduser().resolve()
    return Path.home().resolve()


def _resolve_faraday_home(faraday_home: Path | None = None) -> Path:
    """Resolve Faraday home directory."""
    if faraday_home is not None:
        return Path(faraday_home).expanduser().resolve()
    return paths.home().resolve()


def _ensure_executable(path: Path) -> bool:
    """Ensure a file is executable (0o755). Returns True if changed."""
    if not path.exists():
        return False
    try:
        mode = path.stat().st_mode
        if mode & 0o111:  # Any execute bit set
            return False
        path.chmod(0o755)
        return True
    except OSError:
        return False


def _read_json_file(path: Path) -> dict[str, Any] | None:
    """Read a JSON file, returning None on error."""
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_json_file(path: Path, data: dict[str, Any], *, mode: int = 0o600) -> None:
    """Atomically write a JSON file with specified permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    
    import tempfile
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _backup_file(path: Path, backup_dir: Path) -> str | None:
    """Backup a file to backup_dir, returning the backup path or None."""
    if not path.exists():
        return None
    
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        backup_dir.chmod(0o700)
    except OSError:
        pass
    
    # Use hash of path as backup filename
    import hashlib
    path_hash = hashlib.sha256(str(path).encode()).hexdigest()[:16]
    backup_path = backup_dir / f"{path_hash}.bak"
    
    try:
        shutil.copy2(path, backup_path)
        backup_path.chmod(0o600)
        return str(backup_path)
    except OSError:
        return None


def _is_box_hook_cmd(cmd: str) -> bool:
    """Return True if *cmd* invokes a Faraday Box hook."""
    return (
        "faraday_ops.box.hooks" in cmd
        or "box/wrap.sh" in cmd
        or "box\\wrap.sh" in cmd
        or cmd.strip().startswith("wrap.sh")
    )


def _contains_box_hook(node: Any) -> bool:
    """Recursively check whether a JSON value contains a Faraday Box hook command."""
    if isinstance(node, str):
        return _is_box_hook_cmd(node)
    if isinstance(node, dict):
        return any(_contains_box_hook(v) for v in node.values())
    if isinstance(node, list):
        return any(_contains_box_hook(v) for v in node)
    return False


def _has_box_hooks(path: Path) -> bool:
    """Return True if *path* contains an installed Faraday Box hook entry."""
    data = _read_json_file(path)
    if not data:
        return False
    return _contains_box_hook(data)


def _box_journal_path(fhome: Path) -> Path:
    return fhome / everywhere.JOURNAL_NAME


def _read_box_journal(fhome: Path) -> dict[str, dict[str, dict[str, Any]]]:
    data = _read_json_file(_box_journal_path(fhome))
    return data if isinstance(data, dict) else {}


def _write_box_journal(fhome: Path, data: dict[str, dict[str, dict[str, Any]]]) -> None:
    _write_json_file(_box_journal_path(fhome), data)


def _box_journal_lock(fhome: Path):
    import fcntl
    fhome.mkdir(parents=True, exist_ok=True)
    lock_path = fhome / everywhere.LOCK_FILE
    handle = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            pass
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except BaseException:
        handle.close()
        raise
    return handle


def _restore_file(backup_path: str | None, target: Path) -> bool:
    """Restore a file from backup. Returns True on success."""
    if backup_path is None:
        return False
    
    backup = Path(backup_path)
    if not backup.exists():
        return False
    
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup, target)
        return True
    except OSError:
        return False


def preview_install(
    *,
    tools: Sequence[str] | None = None,
    user_home: Path | None = None,
    faraday_home: Path | None = None,
    python_exe: str | None = None,
    repo_root: Path | None = None,
) -> list[InstallAction]:
    """Preview what install_box would do without writing anything."""
    home = _resolve_home(user_home)
    fhome = _resolve_faraday_home(faraday_home)
    
    if tools is None:
        tools = ["claude", "agy"]
    
    actions: list[InstallAction] = []
    
    for tool in tools:
        if tool == "claude":
            # Claude hooks
            settings_path = home / ".claude" / "settings.json"
            existed = settings_path.exists()
            actions.append(InstallAction(
                tool="claude",
                path=settings_path,
                kind="hooks",
                summary=f"Claude hooks: {settings_path}",
                existed=existed,
            ))
            
            # Claude MCP config
            mcp_path = home / ".claude.json"
            existed = mcp_path.exists()
            actions.append(InstallAction(
                tool="claude",
                path=mcp_path,
                kind="mcp",
                summary=f"Claude MCP: {mcp_path}",
                existed=existed,
            ))
            
            # Claude skills
            skills_dir = home / ".claude" / "skills"
            existed = skills_dir.exists()
            actions.append(InstallAction(
                tool="claude",
                path=skills_dir,
                kind="skills",
                summary=f"Claude skills: {skills_dir}",
                existed=existed,
            ))
        
        elif tool == "agy":
            # Agy hooks
            hooks_path = home / ".gemini" / "config" / "hooks.json"
            existed = hooks_path.exists()
            actions.append(InstallAction(
                tool="agy",
                path=hooks_path,
                kind="hooks",
                summary=f"Agy hooks: {hooks_path}",
                existed=existed,
            ))
            
            # Agy MCP config
            mcp_path = home / ".gemini" / "config" / "mcp_config.json"
            existed = mcp_path.exists()
            actions.append(InstallAction(
                tool="agy",
                path=mcp_path,
                kind="mcp",
                summary=f"Agy MCP: {mcp_path}",
                existed=existed,
            ))
            
            # Agy skills
            skills_dir = home / ".gemini" / "skills"
            existed = skills_dir.exists()
            actions.append(InstallAction(
                tool="agy",
                path=skills_dir,
                kind="skills",
                summary=f"Agy skills: {skills_dir}",
                existed=existed,
            ))
    
    # Faraday config overlay
    config_path = fhome / "config.yaml"
    existed = config_path.exists()
    actions.append(InstallAction(
        tool="faraday",
        path=config_path,
        kind="config",
        summary=f"Faraday config: {config_path}",
        existed=existed,
    ))
    
    # Policy snapshot
    policy_path = fhome / "box" / "policy.json"
    existed = policy_path.exists()
    actions.append(InstallAction(
        tool="faraday",
        path=policy_path,
        kind="snapshot",
        summary=f"Policy snapshot: {policy_path}",
        existed=existed,
    ))
    
    return actions


def install_box(
    *,
    tools: Sequence[str] | None = None,
    yes: bool = False,
    dry_run: bool = False,
    confirm_fn: Callable[[str], bool] | None = None,
    user_home: Path | None = None,
    faraday_home: Path | None = None,
    cfg: dict[str, Any] | None = None,
    python_exe: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Install Box hooks, MCP, and skills for specified tools."""
    home = _resolve_home(user_home)
    fhome = _resolve_faraday_home(faraday_home)
    
    if tools is None:
        tools = ["claude", "agy"]
    
    if python_exe is None:
        python_exe = sys.executable
    
    if repo_root is None:
        repo_root = Path(__file__).parent.parent.parent
    
    # Preview actions
    actions = preview_install(
        tools=tools,
        user_home=user_home,
        faraday_home=faraday_home,
        python_exe=python_exe,
        repo_root=repo_root,
    )
    
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "actions": [
                {
                    "tool": a.tool,
                    "path": str(a.path),
                    "kind": a.kind,
                    "summary": a.summary,
                    "existed": a.existed,
                }
                for a in actions
            ],
        }
    
    # Confirm if not yes
    if not yes:
        if confirm_fn is None:
            print("Install Box hooks/MCP/skills for tools:", ", ".join(tools))
            response = input("Proceed? [y/N]: ").strip().lower()
            confirmed = response in ("y", "yes")
        else:
            confirmed = confirm_fn("Install Box for tools: " + ", ".join(tools))
        
        if not confirmed:
            return {"ok": False, "cancelled": True}
    
    # Ensure wrap.sh is executable
    wrap_sh = (Path(__file__).parent / "wrap.sh").resolve()
    _ensure_executable(wrap_sh)
    wrap_sh_str = str(wrap_sh)

    # Backup and journal setup
    backup_dir = fhome / "shared-copies"
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        backup_dir.chmod(0o700)
    except OSError:
        pass

    journal_lock = _box_journal_lock(fhome)
    mcp_entrypoint = str(repo_root / "mcp_servers" / "faraday_box.py")
    try:
        journal = _read_box_journal(fhome)

        # Process each tool
        for tool in tools:
            if tool == "claude":
                # Claude settings.json hooks
                settings_path = home / ".claude" / "settings.json"
                item_id = "box:claude:hooks"
                existing_record = journal.get(item_id, {}).get("claude")
                backup_path = (
                    existing_record["entry"].get("backup")
                    if isinstance(existing_record, dict) and isinstance(existing_record.get("entry"), dict)
                    else _backup_file(settings_path, backup_dir)
                )

                # Merge matcher-wrapped hooks idempotently for PreToolUse and UserPromptSubmit
                settings = _read_json_file(settings_path) or {}
                hooks = settings.get("hooks", {})
                if not isinstance(hooks, dict):
                    hooks = {}

                box_hook = {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{wrap_sh_str} claude {python_exe}",
                            "onFailure": "block",
                        }
                    ],
                }

                for hook_event in ("PreToolUse", "UserPromptSubmit"):
                    event_hooks = hooks.get(hook_event, [])
                    if not isinstance(event_hooks, list):
                        event_hooks = []
                    if not _contains_box_hook(event_hooks):
                        event_hooks.append(box_hook)
                    hooks[hook_event] = event_hooks

                settings["hooks"] = hooks
                _write_json_file(settings_path, settings)

                # Journal entry
                if item_id not in journal:
                    journal[item_id] = {}
                if "claude" not in journal[item_id]:
                    journal[item_id]["claude"] = {
                        "path": str(settings_path),
                        "key": "hooks",
                        "entry": {
                            "existed": backup_path is not None,
                            "backup": backup_path,
                            "sha256": None,
                            "kind": "hooks",
                        },
                    }

                # Claude MCP config
                mcp_path = home / ".claude.json"
                item_id = "box:claude:mcp"
                existing_mcp_rec = journal.get(item_id, {}).get("claude")
                backup_path = (
                    existing_mcp_rec["entry"].get("backup")
                    if isinstance(existing_mcp_rec, dict) and isinstance(existing_mcp_rec.get("entry"), dict)
                    else _backup_file(mcp_path, backup_dir)
                )

                mcp_config = _read_json_file(mcp_path) or {}
                mcp_servers = mcp_config.get("mcpServers", {})
                if not isinstance(mcp_servers, dict):
                    mcp_servers = {}

                # Add Box MCP server
                mcp_servers["faraday-box"] = {
                    "command": python_exe,
                    "args": [mcp_entrypoint],
                }

                mcp_config["mcpServers"] = mcp_servers
                _write_json_file(mcp_path, mcp_config)

                # Journal entry
                if item_id not in journal:
                    journal[item_id] = {}
                if "claude" not in journal[item_id]:
                    journal[item_id]["claude"] = {
                        "path": str(mcp_path),
                        "key": "mcpServers",
                        "entry": {
                            "existed": backup_path is not None,
                            "backup": backup_path,
                            "sha256": None,
                            "kind": "mcp",
                        },
                    }

                # Claude skills directory
                skills_dir = home / ".claude" / "skills"
                skills_dir.mkdir(parents=True, exist_ok=True)

                # Create faraday-managed marker
                marker = skills_dir / "faraday-managed.json"
                _write_json_file(marker, {"managed": True, "tools": ["claude"]})

            elif tool == "agy":
                # Agy hooks
                hooks_path = home / ".gemini" / "config" / "hooks.json"
                item_id = "box:agy:hooks"
                existing_record = journal.get(item_id, {}).get("agy")
                backup_path = (
                    existing_record["entry"].get("backup")
                    if isinstance(existing_record, dict) and isinstance(existing_record.get("entry"), dict)
                    else _backup_file(hooks_path, backup_dir)
                )

                hooks_config = _read_json_file(hooks_path) or {}
                pre_tool_use = hooks_config.get("PreToolUse", [])
                if not isinstance(pre_tool_use, list):
                    pre_tool_use = []

                box_hook = {
                    "command": f"{wrap_sh_str} agy {python_exe}",
                }

                if not _contains_box_hook(pre_tool_use):
                    pre_tool_use.append(box_hook)
                hooks_config["PreToolUse"] = pre_tool_use
                _write_json_file(hooks_path, hooks_config)

                # Journal entry
                if item_id not in journal:
                    journal[item_id] = {}
                if "agy" not in journal[item_id]:
                    journal[item_id]["agy"] = {
                        "path": str(hooks_path),
                        "key": "PreToolUse",
                        "entry": {
                            "existed": backup_path is not None,
                            "backup": backup_path,
                            "sha256": None,
                            "kind": "hooks",
                        },
                    }

                # Agy MCP config
                mcp_path = home / ".gemini" / "config" / "mcp_config.json"
                item_id = "box:agy:mcp"
                existing_mcp_rec = journal.get(item_id, {}).get("agy")
                backup_path = (
                    existing_mcp_rec["entry"].get("backup")
                    if isinstance(existing_mcp_rec, dict) and isinstance(existing_mcp_rec.get("entry"), dict)
                    else _backup_file(mcp_path, backup_dir)
                )

                mcp_config = _read_json_file(mcp_path) or {}
                mcp_servers = mcp_config.get("mcpServers", {})
                if not isinstance(mcp_servers, dict):
                    mcp_servers = {}

                # Add Box MCP server
                mcp_servers["faraday-box"] = {
                    "command": python_exe,
                    "args": [mcp_entrypoint],
                }

                mcp_config["mcpServers"] = mcp_servers
                _write_json_file(mcp_path, mcp_config)

                # Journal entry
                if item_id not in journal:
                    journal[item_id] = {}
                if "agy" not in journal[item_id]:
                    journal[item_id]["agy"] = {
                        "path": str(mcp_path),
                        "key": "mcpServers",
                        "entry": {
                            "existed": backup_path is not None,
                            "backup": backup_path,
                            "sha256": None,
                            "kind": "mcp",
                        },
                    }

                # Agy skills directory
                skills_dir = home / ".gemini" / "skills"
                skills_dir.mkdir(parents=True, exist_ok=True)

                # Create faraday-managed marker
                marker = skills_dir / "faraday-managed.json"
                _write_json_file(marker, {"managed": True, "tools": ["agy"]})

        # Write Faraday config overlay
        config_path = fhome / "config.yaml"
        item_id = "box:faraday:config"
        existing_cfg_rec = journal.get(item_id, {}).get("faraday")
        backup_path = (
            existing_cfg_rec["entry"].get("backup")
            if isinstance(existing_cfg_rec, dict) and isinstance(existing_cfg_rec.get("entry"), dict)
            else _backup_file(config_path, backup_dir)
        )

        # Load existing config or create new
        if config_path.exists():
            with config_path.open("r", encoding="utf-8") as f:
                config_data = yaml.safe_load(f) or {}
        else:
            config_data = {}

        # Merge box.enabled: true
        if "box" not in config_data or not isinstance(config_data["box"], dict):
            config_data["box"] = {}
        config_data["box"]["enabled"] = True

        # Write atomically
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with config_path.open("w", encoding="utf-8") as f:
            yaml.dump(config_data, f, default_flow_style=False, sort_keys=False)
        config_path.chmod(0o600)

        # Journal entry
        if item_id not in journal:
            journal[item_id] = {}
        if "faraday" not in journal[item_id]:
            journal[item_id]["faraday"] = {
                "path": str(config_path),
                "key": "box.enabled",
                "entry": {
                    "existed": backup_path is not None,
                    "backup": backup_path,
                    "sha256": None,
                    "kind": "config",
                },
            }

        # Write journal
        _write_box_journal(fhome, journal)

    finally:
        journal_lock.close()

    # Write policy snapshot
    snapshot_cfg = {
        **(cfg if isinstance(cfg, dict) else {}),
        "box": {
            **(cfg.get("box") if isinstance(cfg, dict) and isinstance(cfg.get("box"), dict) else {}),
            "enabled": True,
        },
    }
    write_policy_snapshot(snapshot_cfg, home=fhome)
    
    return {
        "ok": True,
        "dry_run": False,
        "actions": [
            {
                "tool": a.tool,
                "path": str(a.path),
                "kind": a.kind,
                "summary": a.summary,
                "existed": a.existed,
            }
            for a in actions
        ],
    }


def uninstall_box(
    *,
    user_home: Path | None = None,
    faraday_home: Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Uninstall Box hooks, MCP, and skills, restoring original files."""
    home = _resolve_home(user_home)
    fhome = _resolve_faraday_home(faraday_home)
    
    journal_lock = _box_journal_lock(fhome)
    try:
        journal = _read_box_journal(fhome)

        # Restore each journaled file
        for item_id, tools in list(journal.items()):
            if not item_id.startswith("box:"):
                continue

            for tool, record in tools.items():
                path_text = record.get("path")
                key = record.get("key")
                entry = record.get("entry", {})

                if not path_text or not key:
                    continue

                target = Path(path_text)
                backup = entry.get("backup")
                existed = entry.get("existed", False)

                if existed and backup:
                    # Restore from backup
                    _restore_file(backup, target)
                elif not existed:
                    # Remove file that didn't exist before
                    try:
                        target.unlink(missing_ok=True)
                    except OSError:
                        pass

            # Remove from journal
            del journal[item_id]

        # Write updated journal
        _write_box_journal(fhome, journal)

    finally:
        journal_lock.close()
    
    # Set box.enabled: false in config
    config_path = fhome / "config.yaml"
    if config_path.exists():
        try:
            with config_path.open("r", encoding="utf-8") as f:
                config_data = yaml.safe_load(f) or {}
            
            if "box" in config_data:
                config_data["box"]["enabled"] = False
            
            with config_path.open("w", encoding="utf-8") as f:
                yaml.dump(config_data, f, default_flow_style=False, sort_keys=False)
            config_path.chmod(0o600)
        except (OSError, yaml.YAMLError):
            pass
    
    # Remove skills directories with faraday-managed.json
    for tool in ["claude", "agy"]:
        if tool == "claude":
            skills_dir = home / ".claude" / "skills"
        else:
            skills_dir = home / ".gemini" / "skills"
        
        marker = skills_dir / "faraday-managed.json"
        if marker.exists():
            try:
                marker.unlink()
            except OSError:
                pass
    
    # Refresh policy snapshot
    write_policy_snapshot(cfg, home=fhome)

    return {"ok": True, "restored": True}


def tool_rungs(
    *,
    cfg: dict[str, Any] | None = None,
    user_home: Path | None = None,
    faraday_home: Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> dict[str, dict[str, Any]]:
    """Compute trust rung for each tool."""
    home = _resolve_home(user_home)
    box_enabled = bool(load_box_config((cfg or {}).get("box")).get("enabled", False)) if cfg else False

    rungs: dict[str, dict[str, Any]] = {}

    # Claude
    claude_installed = which_fn("claude") is not None
    claude_hooks = _has_box_hooks(home / ".claude" / "settings.json")
    if claude_installed and claude_hooks and box_enabled:
        rungs["claude"] = {"rung": 2, "reason": "enforced"}
    elif claude_installed and claude_hooks and not box_enabled:
        rungs["claude"] = {"rung": 0, "reason": "box disabled"}
    elif claude_installed:
        rungs["claude"] = {"rung": 1, "reason": "asked"}
    else:
        rungs["claude"] = {"rung": 0, "reason": "off"}

    # Agy (CLI)
    agy_installed = which_fn("agy") is not None
    agy_hooks = _has_box_hooks(home / ".gemini" / "config" / "hooks.json")
    if agy_installed and agy_hooks and box_enabled:
        rungs["agy"] = {"rung": 2, "reason": "enforced"}
    elif agy_installed and agy_hooks and not box_enabled:
        rungs["agy"] = {"rung": 0, "reason": "box disabled"}
    elif agy_installed:
        rungs["agy"] = {"rung": 1, "reason": "asked"}
    else:
        rungs["agy"] = {"rung": 0, "reason": "off"}
    
    # Agy IDE (capped at rung 1)
    if agy_installed:
        rungs["agy_ide"] = {"rung": 1, "reason": "capped at asked for IDE"}
    else:
        rungs["agy_ide"] = {"rung": 0, "reason": "off"}
    
    # Other tools
    for tool in ["copilot", "opencode", "gemini", "qwen", "hermes"]:
        installed = which_fn(tool) is not None
        if installed:
            rungs[tool] = {"rung": 1, "reason": "asked"}
        else:
            rungs[tool] = {"rung": 0, "reason": "off"}
    
    # Manual tools
    for tool in ["cursor", "windsurf", "cline", "kilo"]:
        rungs[tool] = {"rung": -1, "reason": "manual"}
    
    return rungs


def run_doctor(
    cfg: dict[str, Any] | None = None,
    *,
    user_home: Path | None = None,
    faraday_home: Path | None = None,
) -> dict[str, Any]:
    """Run diagnostic checks and report machine readiness."""
    home = _resolve_home(user_home)
    fhome = _resolve_faraday_home(faraday_home)
    
    checks: dict[str, Any] = {}
    
    # Check bwrap
    from faraday_ops.workbench import sandbox
    checks["bwrap"] = sandbox.available()
    
    # Check PDF tools
    checks["pdftotext"] = shutil.which("pdftotext") is not None
    checks["pdftoppm"] = shutil.which("pdftoppm") is not None
    checks["tesseract"] = shutil.which("tesseract") is not None
    
    # Check wrap.sh executable
    wrap_sh = Path(__file__).parent / "wrap.sh"
    checks["wrap_sh_executable"] = os.access(wrap_sh, os.X_OK) if wrap_sh.exists() else False
    
    # Check local private_ok seat
    seat_spec, refusal = resolve_local_private_seat(cfg or {})
    checks["local_private_seat"] = seat_spec is not None
    if refusal:
        checks["seat_refusal"] = refusal
    
    # Check hooks installed
    claude_hooks = _has_box_hooks(home / ".claude" / "settings.json")
    agy_hooks = _has_box_hooks(home / ".gemini" / "config" / "hooks.json")
    checks["claude_hooks"] = claude_hooks
    checks["agy_hooks"] = agy_hooks
    
    # Check shim latency
    snapshot = load_snapshot(fhome / "box" / "policy.json")
    if snapshot:
        start = time.monotonic()
        for _ in range(10):
            classify_path("/tmp/test", snapshot=snapshot)
        elapsed_ms = (time.monotonic() - start) * 1000 / 10
        checks["shim_latency_ms"] = elapsed_ms
        checks["shim_latency_ok"] = elapsed_ms <= 60.0
    else:
        checks["shim_latency_ms"] = None
        checks["shim_latency_ok"] = False
    
    # Tool rungs
    checks["rungs"] = tool_rungs(cfg=cfg, user_home=user_home, faraday_home=faraday_home)
    
    # Config warnings
    warnings = validate_box_config(cfg)
    checks["warnings"] = warnings
    
    return checks


def get_profile(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Get current profile settings."""
    box_cfg = load_box_config((cfg or {}).get("box"))

    # Try to match a known profile
    for name, profile in PROFILES.items():
        profile_box = profile.get("box", {})
        if all(box_cfg.get(k) == v for k, v in profile_box.items()):
            return {"name": name, "settings": box_cfg}

    return {"name": "custom", "settings": box_cfg}


def set_profile(
    updates: dict[str, Any] | str,
    *,
    faraday_home: Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Set profile settings and write to config."""
    fhome = _resolve_faraday_home(faraday_home)
    preset_name: str | None = updates if isinstance(updates, str) else None

    # Handle preset name as string
    if isinstance(updates, str):
        if updates in PROFILES:
            updates = PROFILES[updates].get("box", {})
        else:
            return {"ok": False, "error": f"unknown profile: {updates}"}

    # Validate updates
    try:
        validated = load_box_config(updates)
    except BoxConfigError as exc:
        return {"ok": False, "error": str(exc)}

    # Load existing config
    config_path = fhome / "config.yaml"
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as f:
            config_data = yaml.safe_load(f) or {}
    else:
        config_data = {}

    # Merge updates
    if "box" not in config_data or not isinstance(config_data["box"], dict):
        config_data["box"] = {}
    config_data["box"].update(validated)

    # Write atomically
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8") as f:
        yaml.dump(config_data, f, default_flow_style=False, sort_keys=False)
    config_path.chmod(0o600)

    # Refresh policy snapshot
    write_policy_snapshot(config_data, home=fhome)

    # Determine profile name
    profile_name = preset_name or "custom"
    if preset_name is None:
        for name, profile in PROFILES.items():
            profile_box = profile.get("box", {})
            if all(validated.get(k) == v for k, v in profile_box.items()):
                profile_name = name
                break

    return {"ok": True, "name": profile_name, "settings": validated}