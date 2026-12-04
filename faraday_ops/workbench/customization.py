"""Owner edits for the agent roster and its declared skill files.

The roster parser in :mod:`faraday_ops.agents` remains the only schema. A draft
is loaded through that parser, linted against the skills on disk, rendered as a
redacted diff, and held as a single-use expiring preview. Apply requires a typed
phrase, refuses if the file changed after the preview, backs up the old bytes,
writes one file atomically, and lints the result again. A post-write failure
restores the backup. Reverting restores a saved byte sequence exactly.

Only declared agents and skills are reachable. Names are checked against the
roster, the resolved skill path must stay inside ``skills/``, and symlinks are
refused. Roster and skill responses redact values under secret-looking keys.
"""

from __future__ import annotations

import contextlib
import copy
import difflib
import hashlib
import hmac
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from .. import fsutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import agents as agents_mod
from .. import paths
from .errors import WorkbenchError
from .store import StoreError, WorkbenchStore

try:
    import yaml
except ImportError:  # pragma: no cover - pinned dependency
    yaml = None

CONFIRM_APPLY_ROSTER = "APPLY ROSTER"
CONFIRM_APPLY_SKILL = "APPLY SKILL"
CONFIRM_REVERT = "REVERT CUSTOMIZATION"
CONFIRM_ROSTER = CONFIRM_APPLY_ROSTER
CONFIRM_SKILL = CONFIRM_APPLY_SKILL
CUSTOMIZATION_TTL_S = 90.0
MAX_REVISIONS = 50
MAX_SKILL_BYTES = 256 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SECRET_KEY = re.compile(
    r"(?:^|[._-])(?:secret|token|password|api[_-]?key|private[_-]?key|credential)(?:$|[._-])",
    re.IGNORECASE,
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _valid_name(value: str) -> bool:
    return bool(NAME_RE.fullmatch(value)) and ".." not in value


@dataclass(frozen=True)
class PendingCustomization:
    preview_id: str
    kind: str
    target: str
    path: Path
    old_digest: str
    new_text: str
    diff: str
    changes: dict[str, list[str]]
    created: float
    expires: float


class CustomizationService:
    def __init__(
        self,
        roster_path: str | os.PathLike[str] | None = None,
        skills_dir: str | os.PathLike[str] | None = None,
        *,
        store: WorkbenchStore | None = None,
        revisions_dir: str | os.PathLike[str] | None = None,
        ttl_s: float = CUSTOMIZATION_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.roster_path = (
            Path(roster_path).expanduser() if roster_path else agents_mod.DEFAULT_ROSTER
        )
        self.skills_dir = (
            Path(skills_dir).expanduser() if skills_dir else agents_mod.SKILLS_DIR
        )
        self.store = store or WorkbenchStore()
        try:
            self.store.migrate()
        except StoreError as exc:
            raise WorkbenchError(500, "store_unavailable", str(exc)) from exc
        self.revisions_dir = (
            Path(revisions_dir).expanduser()
            if revisions_dir
            else paths.state_file("customization-revisions")
        )
        self.ttl_s = max(10.0, float(ttl_s))
        self._clock = clock
        self._pending: dict[str, PendingCustomization] = {}
        self._lock = threading.Lock()
        self._roster_cache: agents_mod.Roster | None = None
        self._roster_sig: tuple[int, int] | None = None
        self._ensure_revision_table()

    # -- reads -----------------------------------------------------------
    def roster(self) -> dict[str, Any]:
        raw = self._read_roster_text()
        roster = self._parse_roster_text(raw)
        problems = self._lint_roster(roster)
        cfg = self._parse_yaml(raw)
        secret_values = self._secret_values(cfg)
        return {
            "ok": True,
            "at": _now(),
            "path": str(self.roster_path),
            "version": roster.version,
            "view_version": agents_mod.__name__.rsplit(".", 1)[-1],
            "raw": self._redact(raw, secret_values),
            "draft": self._redact(raw, secret_values),
            "agents": [agent.as_dict() for agent in roster.agents.values()],
            "owner_only_tools": sorted(roster.owner_only),
            "lint": problems,
            "valid": not problems,
            "confirm": CONFIRM_APPLY_ROSTER,
            "revert_confirm": CONFIRM_REVERT,
            "roster": roster.as_dict(),
            **roster.as_dict(),
        }

    def skills(self) -> dict[str, Any]:
        roster = self._load_roster()
        problems = self._lint_roster(roster)
        raw = self._read_roster_text()
        secret_values = self._secret_values(self._parse_yaml(raw))
        rows: list[dict[str, Any]] = []
        for agent in roster.agents.values():
            for name in agent.skills:
                row: dict[str, Any] = {
                    "agent": agent.name,
                    "name": name,
                    "skill": name,
                    "path": f"{agent.name}/{name}.md",
                    "exists": False,
                }
                try:
                    path = self._skill_target(agent.name, name, roster)
                    row["exists"] = path.is_file()
                    if row["exists"]:
                        meta, body = agents_mod.load_skill(path)
                        meta_values = self._secret_values(meta)
                        row.update(
                            {
                                "tasks": [
                                    str(item) for item in (meta.get("tasks") or [])
                                ],
                                "tools": [
                                    str(item) for item in (meta.get("tools") or [])
                                ],
                                "stop_when": self._redact(
                                    _text(meta.get("stop_when")),
                                    secret_values | meta_values,
                                ),
                                "bytes": len(path.read_bytes()),
                                "updated_at": datetime.fromtimestamp(
                                    path.stat().st_mtime, tz=UTC
                                ).isoformat(),
                            }
                        )
                        row["body"] = self._redact(body, secret_values | meta_values)
                    rows.append(row)
                except WorkbenchError as exc:
                    row["detail"] = exc.message
                    rows.append(row)
                except (OSError, agents_mod.RosterError) as exc:
                    row["detail"] = f"{type(exc).__name__}: {exc}"
                    rows.append(row)
        return {
            "ok": True,
            "at": _now(),
            "root": str(self.skills_dir),
            "skills": rows,
            "rows": rows,
            "files": rows,
            "lint": problems,
            "valid": not problems,
            "confirm": CONFIRM_APPLY_SKILL,
            "revert_confirm": CONFIRM_REVERT,
        }

    def read_skill(self, agent: str, name: str) -> dict[str, Any]:
        roster = self._load_roster()
        path = self._skill_target(agent, name, roster)
        if not path.is_file():
            raise WorkbenchError(
                404, "skill_not_found", f"skill {agent}/{name} is missing"
            )
        text = self._read_text(path)
        meta, body = agents_mod.load_skill(path)
        secret_values = self._secret_values(self._parse_yaml(self._read_roster_text()))
        secret_values |= self._secret_values(meta)
        return {
            "ok": True,
            "at": _now(),
            "agent": agent,
            "name": name,
            "path": f"{agent}/{name}.md",
            "text": self._redact(text, secret_values),
            "content": self._redact(text, secret_values),
            "meta": self._redact(meta, secret_values),
            "body": self._redact(body, secret_values),
            "confirm": CONFIRM_APPLY_SKILL,
            "revert_confirm": CONFIRM_REVERT,
        }

    def revisions(self) -> dict[str, Any]:
        try:
            rows = (
                self.store.connection()
                .execute(
                    "SELECT id, kind, target, diff, created_at, applied "
                    "FROM customization_revisions ORDER BY created_at DESC LIMIT ?",
                    (MAX_REVISIONS,),
                )
                .fetchall()
            )
        except Exception as exc:
            raise WorkbenchError(
                500, "revisions_unavailable", f"{type(exc).__name__}: {exc}"
            ) from exc
        return {
            "ok": True,
            "at": _now(),
            "confirm": CONFIRM_REVERT,
            "revisions": [
                {
                    "id": str(row["id"]),
                    "kind": str(row["kind"]),
                    "target": str(row["target"]),
                    "path": Path(str(row["target"])).name,
                    "diff": str(row["diff"]),
                    "created_at": str(row["created_at"]),
                    "applied": bool(row["applied"]),
                }
                for row in rows
            ],
        }

    # -- roster validation / preview / apply ----------------------------
    def validate_roster(self, draft: dict[str, Any] | str) -> dict[str, Any]:
        raw, roster = self._prepare_roster(draft)
        problems = self._lint_roster(roster)
        if problems:
            raise WorkbenchError(400, "roster_lint_failed", " · ".join(problems))
        old_raw = self._read_roster_text()
        old_cfg = self._parse_yaml(old_raw)
        new_cfg = self._parse_yaml(raw)
        secret_values = self._secret_values(old_cfg) | self._secret_values(new_cfg)
        return {
            "ok": True,
            "at": _now(),
            "valid": True,
            "version": roster.version,
            "agents": [agent.as_dict() for agent in roster.agents.values()],
            "owner_only_tools": sorted(roster.owner_only),
            "roster": roster.as_dict(),
            "lint": [],
            "changes": self._changes(old_cfg, new_cfg),
            "diff": self._diff(
                old_raw,
                raw,
                secret_values,
                fromfile=str(self.roster_path),
                tofile=f"{self.roster_path} (preview)",
            ),
            "raw": self._redact(raw, secret_values),
        }

    def preview_roster(self, draft: dict[str, Any] | str) -> dict[str, Any]:
        validated = self.validate_roster(draft)
        old_raw = self._read_roster_text()
        raw, roster = self._prepare_roster(draft)
        if raw == old_raw:
            raise WorkbenchError(
                400, "no_changes", "the roster already matches this preview"
            )
        old_cfg = self._parse_yaml(old_raw)
        new_cfg = self._parse_yaml(raw)
        secret_values = self._secret_values(old_cfg) | self._secret_values(new_cfg)
        diff = self._diff(
            old_raw,
            raw,
            secret_values,
            fromfile=str(self.roster_path),
            tofile=f"{self.roster_path} (preview)",
        )
        preview_id = secrets.token_urlsafe(12)
        now = self._clock()
        pending = PendingCustomization(
            preview_id=preview_id,
            kind="roster",
            target="roster",
            path=self.roster_path,
            old_digest=hashlib.sha256(old_raw.encode("utf-8")).hexdigest(),
            new_text=raw,
            diff=diff,
            changes=validated["changes"],
            created=now,
            expires=now + self.ttl_s,
        )
        with self._lock:
            self._prune(now)
            self._pending[preview_id] = pending
        return {
            "ok": True,
            "preview_id": preview_id,
            "confirm": CONFIRM_APPLY_ROSTER,
            "expires_at": (
                datetime.now(UTC) + timedelta(seconds=self.ttl_s)
            ).isoformat(),
            "changes": validated["changes"],
            "diff": diff,
            "warnings": self._roster_warnings(roster),
            "roster": roster.as_dict(),
        }

    def apply_roster(
        self, body: dict[str, Any] | str, confirm: str = ""
    ) -> dict[str, Any]:
        pending = self._take(body, confirm)
        if pending.kind != "roster":
            raise WorkbenchError(400, "wrong_preview", "that preview is for a skill")
        if not hmac.compare_digest(
            _text(body.get("confirm") if isinstance(body, dict) else confirm),
            CONFIRM_APPLY_ROSTER,
        ):
            raise WorkbenchError(
                403,
                "confirmation_mismatch",
                f"type {CONFIRM_APPLY_ROSTER} exactly to apply",
            )
        return self._commit(pending)

    # -- skill validation / preview / apply -----------------------------
    def validate_skill(self, agent: str, name: str, text: str) -> dict[str, Any]:
        if not isinstance(text, str):
            raise WorkbenchError(400, "invalid_skill", "skill text must be a string")
        if len(text.encode("utf-8")) > MAX_SKILL_BYTES:
            raise WorkbenchError(413, "skill_too_large", "skill text is too large")
        roster = self._load_roster()
        path = self._skill_target(agent, name, roster)
        meta, body = self._validate_skill_text(roster, agent, name, text, path)
        secret_values = self._secret_values(self._parse_yaml(self._read_roster_text()))
        secret_values |= self._secret_values(meta)
        return {
            "ok": True,
            "at": _now(),
            "valid": True,
            "agent": agent,
            "name": name,
            "path": f"{agent}/{name}.md",
            "meta": self._redact(meta, secret_values),
            "body": self._redact(body, secret_values),
            "lint": [],
            "diff": self._diff(
                self._read_text(path) if path.is_file() else "",
                text,
                secret_values,
                fromfile=str(path),
                tofile=f"{path} (preview)",
            ),
        }

    def preview_skill(
        self,
        body: dict[str, Any] | str,
        name: str = "",
        text: str = "",
    ) -> dict[str, Any]:
        if isinstance(body, dict):
            agent = _text(body.get("agent"))
            name = _text(body.get("name") or body.get("skill") or name)
            text = str(body.get("text") or body.get("content") or text)
        else:
            agent = _text(body)
        validated = self.validate_skill(agent, name, text)
        roster = self._load_roster()
        path = self._skill_target(agent, name, roster)
        old_text = self._read_text(path) if path.is_file() else ""
        if old_text == text:
            raise WorkbenchError(
                400, "no_changes", "the skill already matches this preview"
            )
        secret_values = self._secret_values(self._parse_yaml(self._read_roster_text()))
        secret_values |= self._secret_values(validated["meta"])
        preview_id = secrets.token_urlsafe(12)
        now = self._clock()
        pending = PendingCustomization(
            preview_id=preview_id,
            kind="skill",
            target=f"{agent}/{name}",
            path=path,
            old_digest=hashlib.sha256(old_text.encode("utf-8")).hexdigest(),
            new_text=text,
            diff=validated["diff"],
            changes={"targets": [f"skills/{agent}/{name}.md"]},
            created=now,
            expires=now + self.ttl_s,
        )
        with self._lock:
            self._prune(now)
            self._pending[preview_id] = pending
        return {
            "ok": True,
            "preview_id": preview_id,
            "confirm": CONFIRM_APPLY_SKILL,
            "expires_at": (
                datetime.now(UTC) + timedelta(seconds=self.ttl_s)
            ).isoformat(),
            "agent": agent,
            "name": name,
            "changes": pending.changes,
            "diff": validated["diff"],
            "warnings": [],
        }

    def apply_skill(
        self, body: dict[str, Any] | str, confirm: str = ""
    ) -> dict[str, Any]:
        pending = self._take(body, confirm)
        if pending.kind != "skill":
            raise WorkbenchError(400, "wrong_preview", "that preview is for the roster")
        if not hmac.compare_digest(
            _text(body.get("confirm") if isinstance(body, dict) else confirm),
            CONFIRM_APPLY_SKILL,
        ):
            raise WorkbenchError(
                403,
                "confirmation_mismatch",
                f"type {CONFIRM_APPLY_SKILL} exactly to apply",
            )
        return self._commit(pending)

    # -- revert ----------------------------------------------------------
    def revert(self, body: dict[str, Any] | str, confirm: str = "") -> dict[str, Any]:
        if isinstance(body, dict):
            revision_id = _text(body.get("revision") or body.get("revision_id"))
            confirm = _text(body.get("confirm") or confirm)
        else:
            revision_id, confirm = _text(body), _text(confirm)
        if not revision_id:
            raise WorkbenchError(400, "invalid_revision", "revision is required")
        if not hmac.compare_digest(confirm, CONFIRM_REVERT):
            raise WorkbenchError(
                403,
                "confirmation_mismatch",
                f"type {CONFIRM_REVERT} exactly to revert",
            )
        row = (
            self.store.connection()
            .execute(
                "SELECT * FROM customization_revisions WHERE id = ?", (revision_id,)
            )
            .fetchone()
        )
        if row is None:
            raise WorkbenchError(
                404, "revision_not_found", f"unknown revision {revision_id!r}"
            )
        backup = self.revisions_dir / Path(str(row["path"])).name
        if (
            not backup.is_file()
            or backup.parent.resolve() != self.revisions_dir.resolve()
        ):
            raise WorkbenchError(
                404, "revision_backup_missing", "the revision backup is unavailable"
            )
        kind = str(row["kind"])
        target = str(row["target"])
        path = self._target_path(kind, target)
        try:
            restored = backup.read_text(encoding="utf-8")
            if kind == "roster":
                self._validate_roster_text(restored)
            elif kind == "skill":
                agent, name = self._split_skill_target(target)
                self._validate_skill_text(
                    self._load_roster(), agent, name, restored, path
                )
            else:
                raise WorkbenchError(
                    400, "invalid_revision", f"unknown revision kind {kind!r}"
                )
        except (OSError, WorkbenchError, agents_mod.RosterError) as exc:
            raise WorkbenchError(
                400, "invalid_revision", f"the revision cannot be restored: {exc}"
            ) from exc
        old_text = self._read_text(path) if path.is_file() else ""
        secret_values = self._secret_values(self._parse_yaml(self._read_roster_text()))
        diff = self._diff(
            old_text,
            restored,
            secret_values,
            fromfile=str(path),
            tofile=f"{path} (revert {revision_id})",
        )
        pending = PendingCustomization(
            preview_id=f"revert-{revision_id}",
            kind=kind,
            target=target,
            path=path,
            old_digest=hashlib.sha256(old_text.encode("utf-8")).hexdigest(),
            new_text=restored,
            diff=diff,
            changes={"targets": [str(path)]},
            created=self._clock(),
            expires=self._clock() + self.ttl_s,
        )
        payload = self._commit(pending, label=f"revert:{revision_id}")
        payload["reverted"] = revision_id
        return payload

    # -- internals -------------------------------------------------------
    def _ensure_revision_table(self) -> None:
        try:
            with self.store.transaction() as connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS customization_revisions ("
                    "id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL, "
                    "path TEXT NOT NULL, diff TEXT NOT NULL DEFAULT '', "
                    "created_at TEXT NOT NULL, applied INTEGER NOT NULL DEFAULT 0)"
                )
        except Exception as exc:
            raise WorkbenchError(
                500, "store_unavailable", f"{type(exc).__name__}: {exc}"
            ) from exc

    def _load_roster(self, *, refresh: bool = False) -> agents_mod.Roster:
        try:
            info = self.roster_path.stat()
            sig: tuple[int, int] | None = (info.st_mtime_ns, info.st_size)
        except OSError as exc:
            self._roster_cache = None
            self._roster_sig = None
            raise WorkbenchError(503, "roster_unavailable", str(exc)) from exc
        if self._roster_cache is None or refresh or sig != self._roster_sig:
            try:
                self._roster_cache = agents_mod.load_roster(self.roster_path)
                self._roster_sig = sig
            except (OSError, agents_mod.RosterError) as exc:
                self._roster_cache = None
                self._roster_sig = None
                raise WorkbenchError(503, "roster_unavailable", str(exc)) from exc
        return self._roster_cache

    def _read_roster_text(self) -> str:
        return self._read_text(self.roster_path, code="roster_symlink_refused")

    def _parse_roster_text(self, raw: str) -> agents_mod.Roster:
        if yaml is None:
            raise WorkbenchError(500, "yaml_missing", "PyYAML is required")
        with tempfile.TemporaryDirectory(prefix="faraday-roster-") as directory:
            target = Path(directory) / "agents.yaml"
            target.write_text(raw, encoding="utf-8")
            try:
                return agents_mod.load_roster(target)
            except (OSError, agents_mod.RosterError) as exc:
                raise WorkbenchError(400, "invalid_roster", str(exc)) from exc

    def _validate_roster_text(self, raw: str) -> agents_mod.Roster:
        roster = self._parse_roster_text(raw)
        problems = self._lint_roster(roster)
        if problems:
            raise WorkbenchError(400, "roster_lint_failed", " · ".join(problems))
        return roster

    def _prepare_roster(
        self, draft: dict[str, Any] | str
    ) -> tuple[str, agents_mod.Roster]:
        if isinstance(draft, dict) and set(draft) == {"draft"}:
            draft = draft["draft"]
        if isinstance(draft, str):
            raw = draft
        elif isinstance(draft, dict):
            current = self._parse_yaml(self._read_roster_text())
            merged = copy.deepcopy(current)
            # Merge at the top level so an editor that sends only changed
            # sections does not silently discard unrelated declarations.
            merged.update(copy.deepcopy(draft))
            raw = yaml.safe_dump(merged, sort_keys=False, allow_unicode=True, width=88)
        else:
            raise WorkbenchError(400, "invalid_roster", "send YAML text or an object")
        roster = self._validate_roster_text(raw)
        return raw, roster

    def _lint_roster(self, roster: agents_mod.Roster) -> list[str]:
        try:
            return agents_mod.lint(roster, skills_dir=self.skills_dir)
        except Exception as exc:  # noqa: BLE001 - lint must not crash the service
            return [f"lint failed: {type(exc).__name__}: {exc}"]

    def _validate_skill_text(
        self,
        roster: agents_mod.Roster,
        agent: str,
        name: str,
        text: str,
        path: Path,
    ) -> tuple[dict[str, Any], str]:
        if not text.strip():
            raise WorkbenchError(400, "invalid_skill", "skill text is empty")
        if not text.startswith("---"):
            raise WorkbenchError(
                400, "invalid_skill", f"{path.name} has no frontmatter block"
            )
        with tempfile.TemporaryDirectory(prefix="faraday-skill-") as directory:
            root = Path(directory)
            self._copy_declared_skills(roster, root)
            target = root / agent / f"{name}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            try:
                meta, body = agents_mod.load_skill(target)
            except (OSError, agents_mod.RosterError) as exc:
                raise WorkbenchError(400, "invalid_skill", str(exc)) from exc
            problems = agents_mod.lint(roster, skills_dir=root)
            if problems:
                raise WorkbenchError(400, "skill_lint_failed", " · ".join(problems))
            return meta, body

    def _copy_declared_skills(
        self, roster: agents_mod.Roster, destination: Path
    ) -> None:
        for agent in roster.agents.values():
            for name in agent.skills:
                source = agents_mod.skill_path(agent.name, name, self.skills_dir)
                if source.is_symlink():
                    raise WorkbenchError(
                        409, "skill_symlink_refused", f"{source} is a symlink"
                    )
                if not source.is_file():
                    continue
                target = destination / agent.name / f"{name}.md"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)

    def _skill_target(self, agent: str, name: str, roster: agents_mod.Roster) -> Path:
        if not _valid_name(agent) or not _valid_name(name):
            raise WorkbenchError(
                400, "invalid_skill", "agent and skill names must be simple"
            )
        spec = roster.agents.get(agent)
        if spec is None:
            raise WorkbenchError(404, "unknown_agent", f"unknown agent {agent!r}")
        if name not in spec.skills:
            raise WorkbenchError(
                403, "skill_not_declared", f"{name!r} is not declared by {agent}"
            )
        return self._contained_skill_path(agent, name)

    def _contained_skill_path(self, agent: str, name: str) -> Path:
        if not _valid_name(agent) or not _valid_name(name):
            raise WorkbenchError(
                400, "invalid_skill", "agent and skill names must be simple"
            )
        root = self.skills_dir.resolve()
        path = agents_mod.skill_path(agent, name, self.skills_dir)
        resolved = path.resolve()
        if resolved != root and root not in resolved.parents:
            raise WorkbenchError(
                403, "skill_path_refused", "skill path leaves the skills directory"
            )
        if path.is_symlink():
            raise WorkbenchError(409, "skill_symlink_refused", f"{path} is a symlink")
        if path.exists() and not path.is_file():
            raise WorkbenchError(400, "invalid_skill", f"{path} is not a regular file")
        return path

    def _target_path(self, kind: str, target: str) -> Path:
        if kind == "roster":
            return self.roster_path
        if kind == "skill":
            agent, name = self._split_skill_target(target)
            return self._contained_skill_path(agent, name)
        raise WorkbenchError(400, "invalid_revision", f"unknown revision kind {kind!r}")

    @staticmethod
    def _split_skill_target(target: str) -> tuple[str, str]:
        pieces = target.split("/")
        if len(pieces) != 2 or not all(_valid_name(piece) for piece in pieces):
            raise WorkbenchError(400, "invalid_skill", "invalid skill target")
        return pieces[0], pieces[1]

    def _read_text(self, path: Path, *, code: str = "file_read_failed") -> str:
        if path.is_symlink():
            raise WorkbenchError(409, code, f"{path} is a symlink")
        if not path.is_file():
            raise WorkbenchError(404, "file_not_found", f"{path} is not a file")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise WorkbenchError(500, code, f"cannot read {path}: {exc}") from exc

    def _take(self, body: dict[str, Any] | str, confirm: str) -> PendingCustomization:
        if isinstance(body, dict):
            preview_id = _text(body.get("preview_id"))
            confirm = _text(body.get("confirm") or confirm)
        else:
            preview_id, confirm = _text(body), _text(confirm)
        now = self._clock()
        with self._lock:
            pending = self._pending.pop(preview_id, None)
        if pending is None:
            raise WorkbenchError(
                404, "preview_not_found", "preview not found or already used"
            )
        if now > pending.expires:
            raise WorkbenchError(
                410, "preview_expired", "preview expired; make a new one"
            )
        expected = (
            CONFIRM_APPLY_ROSTER if pending.kind == "roster" else CONFIRM_APPLY_SKILL
        )
        if not hmac.compare_digest(confirm, expected):
            raise WorkbenchError(
                403, "confirmation_mismatch", f"type {expected} exactly to apply"
            )
        return pending

    def _commit(
        self, pending: PendingCustomization, *, label: str = ""
    ) -> dict[str, Any]:
        path = pending.path
        existed = path.is_file()
        old_text = self._read_text(path) if existed else ""
        if hashlib.sha256(old_text.encode("utf-8")).hexdigest() != pending.old_digest:
            raise WorkbenchError(
                409,
                "customization_changed",
                f"{path} changed after this preview; make a new one",
            )
        # Validate the new bytes against the current parser before any write.
        if pending.kind == "roster":
            self._validate_roster_text(pending.new_text)
        else:
            agent, name = self._split_skill_target(pending.target)
            self._validate_skill_text(
                self._load_roster(refresh=True), agent, name, pending.new_text, path
            )
        revision_id = f"rev-{secrets.token_hex(8)}"
        self.revisions_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup = self.revisions_dir / f"{revision_id}.bak"
        try:
            backup.write_text(old_text, encoding="utf-8")
            os.chmod(backup, 0o600)
            with self.store.transaction() as connection:
                connection.execute(
                    "INSERT INTO customization_revisions "
                    "(id, kind, target, path, diff, created_at, applied) "
                    "VALUES (?, ?, ?, ?, ?, ?, 0)",
                    (
                        revision_id,
                        pending.kind,
                        pending.target,
                        backup.name,
                        pending.diff,
                        _now(),
                    ),
                )
            self._atomic_write(path, pending.new_text)
        except Exception as exc:
            self._cleanup_failed(revision_id, backup, path, old_text, existed=existed)
            if isinstance(exc, WorkbenchError):
                raise
            raise WorkbenchError(
                500,
                "customization_write_failed",
                f"{type(exc).__name__}: {exc}",
            ) from exc
        try:
            self._post_write_check(pending.kind, path)
        except Exception as exc:
            self._cleanup_failed(revision_id, backup, path, old_text, existed=existed)
            if isinstance(exc, WorkbenchError):
                raise
            raise WorkbenchError(
                500,
                "post_write_lint_failed",
                f"{type(exc).__name__}: {exc}",
            ) from exc
        with self.store.transaction() as connection:
            connection.execute(
                "UPDATE customization_revisions SET applied = 1 WHERE id = ?",
                (revision_id,),
            )
        self._roster_cache = None
        self._roster_sig = None
        with contextlib.suppress(WorkbenchError):
            self._load_roster(refresh=True)
        if pending.kind == "roster":
            result = self.roster()
        else:
            agent, name = self._split_skill_target(pending.target)
            result = self.read_skill(agent, name)
        result.update(
            {
                "revision": revision_id,
                "applied": True,
                "diff": pending.diff,
                "label": label,
            }
        )
        return result

    def _post_write_check(self, kind: str, path: Path) -> None:
        if kind == "roster":
            try:
                roster = self._load_roster(refresh=True)
            except WorkbenchError as exc:
                raise WorkbenchError(
                    500, "post_write_lint_failed", exc.message
                ) from exc
            problems = self._lint_roster(roster)
            if problems:
                raise WorkbenchError(
                    500, "post_write_lint_failed", " · ".join(problems)
                )
            return
        agent, name = self._split_skill_target(f"{path.parent.name}/{path.stem}")
        meta, _body = agents_mod.load_skill(path)
        if _text(meta.get("agent")) != agent or _text(meta.get("skill")) != name:
            raise WorkbenchError(
                500,
                "post_write_lint_failed",
                f"{path.name}: frontmatter no longer agrees with the roster",
            )
        try:
            roster = self._load_roster(refresh=True)
        except WorkbenchError as exc:
            raise WorkbenchError(500, "post_write_lint_failed", exc.message) from exc
        problems = self._lint_roster(roster)
        if problems:
            raise WorkbenchError(500, "post_write_lint_failed", " · ".join(problems))

    def _cleanup_failed(
        self,
        revision_id: str,
        backup: Path,
        path: Path,
        old_text: str,
        *,
        existed: bool = True,
    ) -> None:
        with contextlib.suppress(Exception):
            if existed:
                if path.exists():
                    self._atomic_write(path, old_text)
            else:
                path.unlink(missing_ok=True)
        with contextlib.suppress(Exception), self.store.transaction() as connection:
            connection.execute(
                "DELETE FROM customization_revisions WHERE id = ?", (revision_id,)
            )
        with contextlib.suppress(OSError):
            backup.unlink()

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        fsutil.atomic_write_text(path, text)

    def _diff(
        self,
        old: str,
        new: str,
        secret_values: set[str],
        *,
        fromfile: str,
        tofile: str,
    ) -> str:
        return "\n".join(
            difflib.unified_diff(
                self._redact(old, secret_values).splitlines(),
                self._redact(new, secret_values).splitlines(),
                fromfile=fromfile,
                tofile=tofile,
                lineterm="",
            )
        )

    @staticmethod
    def _changes(old: dict[str, Any], new: dict[str, Any]) -> dict[str, list[str]]:
        old_keys, new_keys = set(old), set(new)
        changed = [
            key for key in sorted(old_keys & new_keys) if old.get(key) != new.get(key)
        ]
        return {
            "added": sorted(new_keys - old_keys),
            "removed": sorted(old_keys - new_keys),
            "changed": changed,
        }

    @staticmethod
    def _roster_warnings(roster: agents_mod.Roster) -> list[str]:
        warnings: list[str] = []
        for agent in roster.agents.values():
            if agent.status == "resident" and agent.kind != "model":
                warnings.append(f"{agent.name}: a resident non-model agent is unusual")
            if len(agent.tasks) > 10:
                warnings.append(
                    f"{agent.name}: {len(agent.tasks)} tasks is a wide scope"
                )
        return warnings

    def _parse_yaml(self, raw: str) -> dict[str, Any]:
        if yaml is None:
            raise WorkbenchError(500, "yaml_missing", "PyYAML is required")
        try:
            parsed = yaml.safe_load(raw)
        except ValueError as exc:
            raise WorkbenchError(400, "invalid_yaml", str(exc)) from exc
        if not isinstance(parsed, dict):
            raise WorkbenchError(400, "invalid_yaml", "the document must be a mapping")
        return parsed

    def _secret_values(self, value: Any, key: str = "") -> set[str]:
        found: set[str] = set()
        if isinstance(value, dict):
            for child_key, child in value.items():
                found |= self._secret_values(child, str(child_key))
        elif isinstance(value, list):
            for child in value:
                found |= self._secret_values(child, key)
        elif key and SECRET_KEY.search(key) and not key.lower().endswith("_file"):
            text = _text(value)
            if len(text) >= 3:
                found.add(text)
        return found

    @staticmethod
    def _redact(value: Any, secret_values: set[str]) -> Any:
        if isinstance(value, str):
            clean = value
            for secret in sorted(secret_values, key=len, reverse=True):
                if secret:
                    clean = clean.replace(secret, "<redacted>")
            return clean
        if isinstance(value, dict):
            return {
                key: CustomizationService._redact(child, secret_values)
                for key, child in value.items()
            }
        if isinstance(value, list):
            return [
                CustomizationService._redact(child, secret_values) for child in value
            ]
        return value

    def _prune(self, now: float) -> None:
        for preview_id, pending in list(self._pending.items()):
            if now > pending.expires:
                self._pending.pop(preview_id, None)
