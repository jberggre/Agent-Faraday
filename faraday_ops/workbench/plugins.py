"""Local plugin registry with a fixed manifest and no code import.

A plugin is a directory containing ``plugin.json`` and a relative entrypoint for
one existing boundary: an MCP server, a skill pack, or an automation pack. The
control process copies the directory into ``~/.faraday/plugins/<id>`` and records
metadata in SQLite. It never imports plugin Python, runs its entrypoint, or
returns an environment value. Installation is disabled by default; enabling is a
separate owner action. Removal moves the directory to the harness trash, never
deletes it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .. import paths
from .errors import WorkbenchError
from .store import StoreError, WorkbenchStore

try:
    import yaml
except ImportError:  # pragma: no cover - pinned dependency
    yaml = None

MANIFEST_NAME = "plugin.json"
DEFAULT_PERMISSIONS = frozenset({"mcp", "skill", "automation", "read", "network"})
KINDS = frozenset({"mcp", "skill", "automation"})
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
PERMISSION_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}(?::[a-z0-9_.-]{1,80})?$")
MAX_FILES = 500
MAX_BYTES = 20 * 1024 * 1024
SENSITIVE = re.compile(
    r"(secret|token|password|api[_-]?key|private[_-]?key|credential)", re.IGNORECASE
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


class PluginRegistry:
    def __init__(
        self,
        store: WorkbenchStore | None = None,
        *,
        plugins_dir: str | os.PathLike[str] | None = None,
        trash_dir: str | os.PathLike[str] | None = None,
        config_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self.store = store or WorkbenchStore()
        try:
            self.store.migrate()
        except StoreError as exc:
            raise WorkbenchError(500, "store_unavailable", str(exc)) from exc
        self.plugins_dir = (
            Path(plugins_dir).expanduser()
            if plugins_dir
            else paths.workbench_plugins_dir()
        )
        self.trash_dir = (
            Path(trash_dir).expanduser() if trash_dir else paths.workbench_trash_dir()
        )
        self.config_path = (
            Path(config_path).expanduser()
            if config_path
            else Path(__file__).resolve().parent.parent.parent
            / "config"
            / "plugins.yaml"
        )
        self._permissions = self._load_permissions()

    # -- read ------------------------------------------------------------
    def list(self) -> dict[str, Any]:
        try:
            rows = (
                self.store.connection()
                .execute("SELECT * FROM plugin_registry ORDER BY updated_at DESC")
                .fetchall()
            )
        except Exception as exc:
            raise WorkbenchError(
                500, "plugin_registry_unavailable", f"{type(exc).__name__}: {exc}"
            ) from exc
        plugins = [self._record(row) for row in rows]
        return {
            "ok": True,
            "at": _now(),
            "root": str(self.plugins_dir),
            "plugins": plugins,
        }

    def health(self, plugin_id: str) -> dict[str, Any]:
        row = self._row(plugin_id)
        record = self._record(row)
        return {"ok": True, "at": _now(), **record, "plugin": record, "health": record}

    def authorize(self, plugin_id: str, permission: str) -> bool:
        row = self._row(plugin_id)
        if not bool(row["enabled"]):
            return False
        manifest = self._manifest_row(row)
        return _text(permission) in manifest.get("permissions", [])

    # -- validation ------------------------------------------------------
    def validate(
        self, manifest: dict[str, Any] | str | os.PathLike[str]
    ) -> dict[str, Any]:
        if isinstance(manifest, (str, os.PathLike)):
            path = Path(manifest).expanduser()
            manifest = self._read_manifest(path if path.is_dir() else path.parent)
        if not isinstance(manifest, dict):
            raise WorkbenchError(
                400, "invalid_plugin", "plugin.json must contain an object"
            )
        plugin_id = _text(manifest.get("id"))
        if not ID_RE.fullmatch(plugin_id):
            raise WorkbenchError(
                400,
                "invalid_plugin",
                "plugin id must be lowercase letters, digits, '-' or '_'",
            )
        version = _text(manifest.get("version"))
        if not VERSION_RE.fullmatch(version):
            raise WorkbenchError(
                400, "invalid_plugin", "plugin version must be MAJOR.MINOR.PATCH"
            )
        entrypoint = _text(manifest.get("entrypoint"))
        if not entrypoint or entrypoint.startswith(("/", "\\")) or "\\" in entrypoint:
            raise WorkbenchError(
                400, "invalid_plugin", "plugin entrypoint must be a relative POSIX path"
            )
        parts = PurePosixPath(entrypoint).parts
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise WorkbenchError(
                400,
                "invalid_plugin",
                "plugin entrypoint cannot traverse outside its directory",
            )
        kind = _text(manifest.get("kind") or manifest.get("type")) or self._infer_kind(
            entrypoint
        )
        if kind not in KINDS:
            raise WorkbenchError(
                400, "invalid_plugin", "plugin kind must be mcp, skill or automation"
            )
        permissions = manifest.get("permissions")
        if not isinstance(permissions, list) or not all(
            isinstance(item, str) for item in permissions
        ):
            raise WorkbenchError(
                400, "invalid_plugin", "plugin permissions must be a list of strings"
            )
        normalized_permissions = []
        for permission in permissions:
            if (
                not PERMISSION_RE.fullmatch(permission)
                or permission.split(":", 1)[0] not in self._permissions
            ):
                raise WorkbenchError(
                    400,
                    "permission_denied",
                    f"plugin permission {permission!r} is not allowed",
                )
            normalized_permissions.append(permission)
        env_names = manifest.get("env_names")
        if env_names is None and isinstance(manifest.get("env"), dict):
            env_names = list(manifest["env"].keys())
        if env_names is None and isinstance(manifest.get("env"), list):
            env_names = manifest["env"]
        if env_names is None:
            env_names = []
        if not isinstance(env_names, list) or not all(
            isinstance(item, str) and item.strip() for item in env_names
        ):
            raise WorkbenchError(
                400, "invalid_plugin", "plugin env_names must be a list of names"
            )
        mcp = manifest.get("mcp")
        if mcp is not None and not isinstance(mcp, dict):
            raise WorkbenchError(
                400, "invalid_plugin", "plugin mcp entry must be an object"
            )
        if isinstance(mcp, dict) and "command" in mcp:
            command = mcp.get("command")
            if (
                not isinstance(command, list)
                or not command
                or not all(isinstance(item, str) and item for item in command)
            ):
                raise WorkbenchError(
                    400,
                    "invalid_plugin",
                    "plugin mcp command must be a non-empty string list",
                )
        normalized = dict(manifest)
        normalized.update(
            {
                "id": plugin_id,
                "name": _text(manifest.get("name")) or plugin_id,
                "version": version,
                "kind": kind,
                "entrypoint": entrypoint,
                "permissions": normalized_permissions,
                "env_names": list(dict.fromkeys(_text(item) for item in env_names)),
            }
        )
        # Validation is also used by the install path, but its response must be
        # safe to show: env values are names in lists and redacted in details.
        return self._public_manifest(normalized)

    # -- install / lifecycle ---------------------------------------------
    def install(self, source_path: str | os.PathLike[str]) -> dict[str, Any]:
        source = Path(source_path).expanduser()
        try:
            source = source.resolve(strict=True)
        except OSError as exc:
            raise WorkbenchError(
                404,
                "plugin_source_missing",
                f"plugin directory is not available: {exc}",
            ) from exc
        if not source.is_dir():
            raise WorkbenchError(
                400, "invalid_plugin", "plugin source must be a directory"
            )
        manifest = self.validate(self._read_manifest(source))
        plugin_id = manifest["id"]
        destination = self.plugins_dir / plugin_id
        if destination.exists():
            raise WorkbenchError(
                409, "plugin_exists", f"plugin {plugin_id!r} is already installed"
            )
        self._check_entrypoint(source, manifest["entrypoint"])
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._copy_tree(source, destination)
            installed_manifest = self.validate(self._read_manifest(destination))
            with self.store.transaction() as connection:
                connection.execute(
                    "INSERT INTO plugin_registry (id, path, manifest, enabled, status, updated_at) VALUES (?, ?, ?, 0, 'installed', ?)",
                    (
                        plugin_id,
                        str(destination),
                        json.dumps(installed_manifest, sort_keys=True),
                        _now(),
                    ),
                )
        except WorkbenchError:
            with contextlib.suppress(OSError):
                shutil.rmtree(destination)
            raise
        except Exception as exc:
            with contextlib.suppress(OSError):
                shutil.rmtree(destination)
            raise WorkbenchError(
                500, "plugin_install_failed", f"{type(exc).__name__}: {exc}"
            ) from exc
        return {"ok": True, "at": _now(), "plugin": self._record(self._row(plugin_id))}

    def enable(self, plugin_id: str) -> dict[str, Any]:
        row = self._row(plugin_id)
        record = self._record(row)
        if not record["healthy"]:
            raise WorkbenchError(
                409,
                "plugin_unavailable",
                record["detail"] or "plugin files are unavailable",
            )
        self._set_enabled(plugin_id, True)
        return {"ok": True, "at": _now(), "plugin": self._record(self._row(plugin_id))}

    def disable(self, plugin_id: str) -> dict[str, Any]:
        self._row(plugin_id)
        self._set_enabled(plugin_id, False)
        return {"ok": True, "at": _now(), "plugin": self._record(self._row(plugin_id))}

    def remove(self, plugin_id: str) -> dict[str, Any]:
        row = self._row(plugin_id)
        self._set_enabled(plugin_id, False)
        source = Path(str(row["path"]))
        trashed = ""
        if source.exists():
            self.trash_dir.mkdir(parents=True, exist_ok=True)
            target = (
                self.trash_dir
                / f"{plugin_id}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}"
            )
            suffix = 1
            while target.exists():
                target = (
                    self.trash_dir
                    / f"{plugin_id}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{suffix}"
                )
                suffix += 1
            try:
                shutil.move(str(source), str(target))
                trashed = str(target)
            except OSError as exc:
                raise WorkbenchError(
                    500,
                    "plugin_remove_failed",
                    f"could not move plugin to trash: {exc}",
                ) from exc
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM plugin_registry WHERE id = ?", (plugin_id,))
        return {
            "ok": True,
            "at": _now(),
            "id": plugin_id,
            "trashed": trashed,
            "removed": True,
        }

    # -- internals -------------------------------------------------------
    def _load_permissions(self) -> frozenset[str]:
        if yaml is None:
            return DEFAULT_PERMISSIONS
        try:
            raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return DEFAULT_PERMISSIONS
        values = raw.get("permissions") if isinstance(raw, dict) else None
        if not isinstance(values, list) or not all(
            isinstance(item, str) for item in values
        ):
            return DEFAULT_PERMISSIONS
        return frozenset(values) or DEFAULT_PERMISSIONS

    @staticmethod
    def _infer_kind(entrypoint: str) -> str:
        suffix = PurePosixPath(entrypoint).suffix.lower()
        if suffix == ".py":
            return "mcp"
        if suffix in {".json", ".yaml", ".yml"}:
            return "automation"
        return "skill"

    @staticmethod
    def _read_manifest(directory: Path) -> dict[str, Any]:
        manifest_path = directory / MANIFEST_NAME
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise WorkbenchError(
                400, "plugin_manifest_missing", f"{manifest_path} is missing"
            ) from exc
        except (OSError, ValueError) as exc:
            raise WorkbenchError(
                400, "invalid_plugin", f"{manifest_path} is not valid JSON: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise WorkbenchError(
                400, "invalid_plugin", "plugin.json must contain an object"
            )
        return raw

    @staticmethod
    def _check_entrypoint(directory: Path, entrypoint: str) -> Path:
        target = (directory / entrypoint).resolve()
        try:
            target.relative_to(directory.resolve())
        except ValueError as exc:
            raise WorkbenchError(
                400,
                "plugin_path_traversal",
                "plugin entrypoint resolves outside its directory",
            ) from exc
        if not target.exists():
            raise WorkbenchError(
                400,
                "plugin_entrypoint_missing",
                f"plugin entrypoint {entrypoint!r} does not exist",
            )
        return target

    def _copy_tree(self, source: Path, destination: Path) -> None:
        files = 0
        total = 0
        destination.mkdir(parents=True, exist_ok=False)
        for root, dirs, names in os.walk(source, followlinks=False):
            root_path = Path(root)
            for name in list(dirs):
                if (root_path / name).is_symlink():
                    raise WorkbenchError(
                        400,
                        "plugin_symlink_refused",
                        "plugin directories may not contain symlinks",
                    )
            for name in names:
                source_file = root_path / name
                if source_file.is_symlink():
                    raise WorkbenchError(
                        400,
                        "plugin_symlink_refused",
                        "plugin files may not be symlinks",
                    )
                relative = source_file.relative_to(source)
                target_file = destination / relative
                target_file.parent.mkdir(parents=True, exist_ok=True)
                try:
                    size = source_file.stat().st_size
                    total += size
                    files += 1
                    if files > MAX_FILES or total > MAX_BYTES:
                        raise WorkbenchError(
                            413,
                            "plugin_too_large",
                            "plugin exceeds the local install size limit",
                        )
                    shutil.copy2(source_file, target_file)
                except OSError as exc:
                    raise WorkbenchError(
                        500,
                        "plugin_install_failed",
                        f"could not copy {relative}: {exc}",
                    ) from exc

    def _row(self, plugin_id: str) -> Any:
        row = (
            self.store.connection()
            .execute("SELECT * FROM plugin_registry WHERE id = ?", (_text(plugin_id),))
            .fetchone()
        )
        if row is None:
            raise WorkbenchError(
                404, "plugin_not_found", f"unknown plugin {plugin_id!r}"
            )
        return row

    def _set_enabled(self, plugin_id: str, enabled: bool) -> None:
        with self.store.transaction() as connection:
            connection.execute(
                "UPDATE plugin_registry SET enabled = ?, status = ?, updated_at = ? WHERE id = ?",
                (
                    1 if enabled else 0,
                    "enabled" if enabled else "disabled",
                    _now(),
                    plugin_id,
                ),
            )

    def _manifest_row(self, row: Any) -> dict[str, Any]:
        try:
            raw = json.loads(row["manifest"])
        except (TypeError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _record(self, row: Any) -> dict[str, Any]:
        manifest = self._manifest_row(row)
        public = self._public_manifest(manifest)
        path = Path(str(row["path"]))
        entrypoint = _text(public.get("entrypoint"))
        healthy = True
        detail = ""
        if not path.is_dir():
            healthy, detail = False, "plugin directory is missing"
        elif not (path / MANIFEST_NAME).is_file():
            healthy, detail = False, "plugin.json is missing"
        elif entrypoint:
            try:
                self._check_entrypoint(path, entrypoint)
            except WorkbenchError as exc:
                healthy, detail = False, exc.message
        return {
            "id": str(row["id"]),
            "name": _text(public.get("name")) or str(row["id"]),
            "version": _text(public.get("version")),
            "kind": _text(public.get("kind")),
            "entrypoint": entrypoint,
            "permissions": public.get("permissions")
            if isinstance(public.get("permissions"), list)
            else [],
            "env_names": public.get("env_names")
            if isinstance(public.get("env_names"), list)
            else [],
            "enabled": bool(row["enabled"]),
            "status": str(row["status"]),
            "healthy": healthy,
            "detail": detail,
            "path": str(path),
            "installed_at": str(row["updated_at"]),
            "manifest": public,
        }

    def _public_manifest(self, value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            if key.lower() in {"env", "environment"}:
                return {str(item): "<redacted>" for item in value}
            return {str(k): self._public_manifest(v, str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self._public_manifest(item, key) for item in value]
        if key and SENSITIVE.search(key) and key.lower() not in {"env_names"}:
            return "<redacted>"
        return value
