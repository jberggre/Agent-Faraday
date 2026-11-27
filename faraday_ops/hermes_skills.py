"""Install Faraday's skills where Hermes can actually find them.

`config/agents.yaml` names each agent's skills and `skills/<agent>/<skill>.md`
holds the procedure. Hermes loads `skills/<category>/<name>/SKILL.md`
and ignores a loose `.md`, so a plain copy installs every procedure into a place
nothing reads.

Measured 2026-11-20: `~/.hermes/skills/dispatcher/route-request.md` existed, and
`skill_view("skills/dispatcher/route-request.md")` answered "not found" while the
front desk improvised a procedure instead. This module translates one layout into
the other at install time, so the repository keeps the contract its own lint
checks and Hermes gets the shape it scans.
"""
from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import Any

from . import agents as agents_mod

CATEGORY = "faraday"
VERSION = "1.0.0"
SUMMARY_CHARS = 180


def default_dest() -> Path:
    """`$HERMES_HOME/skills`, falling back to `~/.hermes/skills`."""
    home = os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")
    return Path(home).expanduser() / "skills"


def skill_file(agent: str, skill: str, dest: str | os.PathLike[str] | None = None) -> Path:
    """Where one translated skill lives. Hermes takes the directory name as its name."""
    return Path(dest).expanduser() / CATEGORY / agent / skill / "SKILL.md"


def summary(body: str) -> str:
    """The first prose line of the procedure, as Hermes' one-line description.

    Taken from the body rather than restated here: a description that drifts
    from the procedure is how a skill gets loaded for the wrong request.
    """
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-", ">", "|", "`")):
            continue
        line = " ".join(line.split())
        return line if len(line) <= SUMMARY_CHARS else line[: SUMMARY_CHARS - 3] + "..."
    return ""


def render(meta: dict[str, Any], body: str, *, agent: str, skill: str) -> str:
    """One Hermes skill file: its frontmatter, plus the procedure unchanged."""
    import yaml

    tasks = [str(task) for task in (meta.get("tasks") or [])]
    tools = [str(tool) for tool in (meta.get("tools") or [])]
    frontmatter = {
        "name": skill,
        "description": summary(body),
        "version": VERSION,
        "metadata": {
            "hermes": {"tags": ["faraday", agent]},
            "faraday": {
                "agent": agent,
                "tasks": tasks,
                "tools": tools,
                "max_steps": meta.get("max_steps"),
                "stop_when": meta.get("stop_when"),
                "escalate": meta.get("escalate"),
            },
        },
    }
    block = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True, width=88)
    return f"---\n{block}---\n\n{body.strip()}\n"


def install(dest: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Write every declared skill in Hermes' layout, and clear the loose files.

    A loose `skills/<agent>/<skill>.md` is removed only when its name matches a
    skill this roster declares, and the directory only when that leaves it empty:
    a Hermes-bundled category that happens to share an agent's name is left alone.
    """
    root = Path(dest).expanduser() if dest else default_dest()
    roster = agents_mod.load_roster()
    written: list[str] = []
    removed: list[str] = []
    for agent in roster.agents.values():
        for skill in agent.skills:
            source = agents_mod.skill_path(agent.name, skill)
            meta, body = agents_mod.load_skill(source)
            target = skill_file(agent.name, skill, root)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(render(meta, body, agent=agent.name, skill=skill), encoding="utf-8")
            written.append(str(target))

            stale = root / agent.name / f"{skill}.md"
            if stale.is_file():
                stale.unlink()
                removed.append(str(stale))
        legacy = root / agent.name
        if legacy.is_dir() and not any(legacy.iterdir()):
            with contextlib.suppress(OSError):
                legacy.rmdir()
    return {"ok": True, "dest": str(root), "written": written, "removed": removed}


def uninstall(dest: str | os.PathLike[str] | None = None) -> list[str]:
    """Remove the translated tree. Used by tests and by a hub teardown."""
    root = Path(dest).expanduser() if dest else default_dest()
    target = root / CATEGORY
    if not target.is_dir():
        return []
    removed = [str(path) for path in sorted(target.rglob("*"))]
    shutil.rmtree(target)
    return removed
