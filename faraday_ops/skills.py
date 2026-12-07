"""Procedural skills: the files an agent reads before it acts.

`skills/<agent>/<skill>.md` is the working procedure for one task. This module
loads them from this checkout and from `~/.faraday/skills`, so a skill no longer
has to be installed into `~/.hermes/skills` to exist. The frontmatter contract is
the one `agents --lint` already enforces: `skill` equals the stem, `agent` equals
the directory, and `tasks` names ids from `config/agents.yaml`.

The importer is a copy, never a symlink: `~/.hermes` is a frozen backup after the
cutover, and a skill edited there must not silently change what Faraday runs.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import paths as paths_mod

FRONTMATTER = "---"


@dataclass
class Skill:
    name: str
    title: str
    agent: str
    path: Path
    source: str
    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def description(self) -> str:
        """One line on when to use the skill (Claude-format `description`)."""
        return str(self.frontmatter.get("description") or self.title).strip()

    @property
    def tasks(self) -> list[str]:
        raw = self.frontmatter.get("tasks")
        if isinstance(raw, str):
            return [item.strip() for item in raw.split(",") if item.strip()]
        if isinstance(raw, (list, tuple)):
            return [str(item) for item in raw]
        return []

    def as_dict(self, *, body: bool = False) -> dict[str, Any]:
        payload = {
            "name": self.name,
            "title": self.title,
            "agent": self.agent,
            "source": self.source,
            "path": str(self.path),
            "description": self.description,
            "tasks": self.tasks,
            "stop_when": self.frontmatter.get("stop_when", ""),
            "warnings": list(self.warnings),
        }
        if body:
            payload["body"] = self.body
            payload["frontmatter"] = dict(self.frontmatter)
        return payload


def roots(cfg: dict[str, Any] | None = None) -> list[tuple[str, Path]]:
    """Faraday's skill trees, then any extra ones (e.g. ~/.claude/skills).

    `skills.extra_roots` in config adds directories of Claude-format skills
    (`<name>/SKILL.md`) so the wider skill ecosystem works unchanged.
    """
    rows = [("repo", config_mod.REPO_ROOT / "skills")]
    try:
        rows.append(("home", paths_mod.skills_dir()))
    except OSError:
        pass
    extra = config_mod.get(cfg or {}, "skills", "extra_roots", default=[]) or []
    if isinstance(extra, list):
        for raw in extra:
            rows.append(("extra", Path(str(raw)).expanduser()))
    from . import plugin_data

    for folder in plugin_data.dirs(plugin_data.SKILLS):
        rows.append(("plugin", folder))
    return rows


def _split(text: str) -> tuple[dict[str, Any], str, list[str]]:
    warnings: list[str] = []
    if not text.startswith(FRONTMATTER):
        return {}, text, ["no frontmatter block"]
    parts = text.split(FRONTMATTER, 2)
    if len(parts) < 3:
        return {}, text, ["unterminated frontmatter block"]
    raw, body = parts[1], parts[2].lstrip("\n")
    try:
        import yaml
    except ImportError:  # pragma: no cover - dependency is pinned
        return {}, body, ["PyYAML is unavailable"]
    try:
        loaded = yaml.safe_load(raw)
    except Exception as exc:  # noqa: BLE001 - a bad skill is reported, not fatal
        return {}, body, [f"frontmatter does not parse: {exc}"]
    if not isinstance(loaded, dict):
        return {}, body, ["frontmatter is not a mapping"]
    return loaded, body, warnings


def _title(body: str, fallback: str) -> str:
    for line in body.splitlines():
        if line.startswith("#"):
            return line.lstrip("# ").strip() or fallback
    return fallback


def load_skill(path: Path, *, source: str = "") -> Skill:
    text = path.read_text(encoding="utf-8")
    meta, body, warnings = _split(text)
    if path.name == "SKILL.md":
        # Claude format: the directory is the skill, `name` and `description`
        # are its frontmatter, and it belongs to no single agent.
        name = str(meta.get("name") or path.parent.name)
        if not meta.get("description"):
            warnings.append("SKILL.md has no description")
        return Skill(
            name=name,
            title=_title(body, name.replace("-", " ").title()),
            agent="",
            path=path,
            source=source,
            frontmatter=meta,
            body=body,
            warnings=warnings,
        )
    agent = str(meta.get("agent") or path.parent.name)
    name = str(meta.get("skill") or path.stem)
    if meta.get("skill") and str(meta["skill"]) != path.stem:
        warnings.append(f"`skill: {meta['skill']}` does not match the filename {path.stem}")
    if meta.get("agent") and str(meta["agent"]) != path.parent.name:
        warnings.append(f"`agent: {meta['agent']}` does not match the directory {path.parent.name}")
    return Skill(
        name=f"{agent}/{name}" if agent else name,
        title=_title(body, path.stem.replace("-", " ").title()),
        agent=agent,
        path=path,
        source=source,
        frontmatter=meta,
        body=body,
        warnings=warnings,
    )


def _run_visible(market_mod: Any, root: Path, path: Path) -> bool:
    """An installed skill is its SKILL.md, only while enabled and unchanged; its other files are not skills."""
    try:
        top = root / path.relative_to(root).parts[0]
    except (ValueError, IndexError):
        return True
    if not (top / market_mod.MANIFEST).is_file():
        return True
    return path == top / "SKILL.md" and market_mod.is_visible(top)


def list_skills(cfg: dict[str, Any] | None = None) -> list[Skill]:
    rows: list[Skill] = []
    seen: dict[str, Skill] = {}
    # A skill installed through `faraday market` is a run-visible skill only
    # while it is both enabled and unchanged; a disabled or edited install stays
    # on disk but must not reach a run.
    try:
        from . import market as market_mod
    except ImportError:  # pragma: no cover - market is part of this build
        market_mod = None
    for label, root in roots(cfg):
        if not root.is_dir():
            continue
        # Claude-format trees hold references and examples next to each
        # SKILL.md; only the SKILL.md files themselves are skills.
        pattern = "*/SKILL.md" if label == "extra" else "*.md"
        for path in sorted(root.rglob(pattern) if label != "extra" else root.glob(pattern)):
            if path.name.lower() == "readme.md":
                continue
            try:
                skill = load_skill(path, source=label)
            except OSError:
                continue
            if market_mod is not None and not _run_visible(market_mod, root, path):
                continue
            if skill.name in seen:
                skill.warnings.append(f"shadowed by {seen[skill.name].path}")
                rows.append(skill)
                continue
            seen[skill.name] = skill
            rows.append(skill)
    return sorted(rows, key=lambda item: (item.name, item.source))


def find(cfg: dict[str, Any] | None, name: str) -> Skill | None:
    wanted = str(name or "").strip().strip("/")
    if not wanted:
        return None
    rows = list_skills(cfg)
    for skill in rows:
        if skill.source == "repo" and wanted in (
            skill.name,
            skill.path.stem,
            f"{skill.agent}/{skill.path.stem}",
        ):
            return skill
    for skill in rows:
        if wanted in (skill.name, skill.path.stem, f"{skill.agent}/{skill.path.stem}"):
            return skill
    return None


def search(cfg: dict[str, Any] | None, query: str) -> list[Skill]:
    needle = str(query or "").strip().lower()
    if not needle:
        return []
    hits = []
    for skill in list_skills(cfg):
        haystack = f"{skill.name} {skill.title} {skill.body}".lower()
        if needle in haystack:
            hits.append(skill)
    return hits


def import_tree(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Copy `**/*.md` into the destination, preserving the agent directory.

    Idempotent: an existing file is skipped unless `overwrite` is set, so running
    the import twice does not churn mtimes or resurrect a skill that was retired.
    """
    src = Path(source).expanduser()
    dest = Path(destination).expanduser()
    if not src.is_dir():
        return {"ok": False, "reason": f"not a directory: {src}", "copied": 0, "skipped": 0}
    copied, skipped, warnings = 0, 0, []
    for path in sorted(src.rglob("*.md")):
        relative = path.relative_to(src)
        target = dest / relative
        if target.exists() and not overwrite:
            skipped += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        try:
            skill = load_skill(target, source="import")
        except OSError as exc:
            warnings.append(f"{relative}: {exc}")
            continue
        warnings.extend(f"{relative}: {line}" for line in skill.warnings)
        copied += 1
    return {
        "ok": True,
        "source": str(src),
        "destination": str(dest),
        "copied": copied,
        "skipped": skipped,
        "warnings": warnings[:20],
    }


def report(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = list_skills(cfg)
    by_agent: dict[str, int] = {}
    for skill in rows:
        by_agent[skill.agent] = by_agent.get(skill.agent, 0) + 1
    return {
        "count": len(rows),
        "by_source": {
            label: sum(1 for skill in rows if skill.source == label) for label, _ in roots(cfg)
        },
        "by_agent": dict(sorted(by_agent.items())),
        "warnings": [f"{skill.name}: {line}" for skill in rows for line in skill.warnings][:20],
    }
