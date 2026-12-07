"""The agent roster as a closed contract.

See also: `active_agents.py` (runs in flight now) and `workbench/agentdefs.py` (named sub-agent definitions).

`config/agents.yaml` names every agent, its mandate, the tools it may call and
the tasks it may run.  Plugin data folders may supply an `agents.yaml` overlay
that adds agents, tasks, skills and tools to that base roster.  `skills/<agent>/<skill>.md`
holds the procedure; plugin skill folders are searched as a fallback.
This module loads them, checks they agree, and answers one question for the
caller: *is this agent allowed to run this task with this tool?*

The point is not documentation. Hermes is an external orchestrator, so the only
way to keep four policies on a 16 GB box from roaming is to make the scope
machine-checkable: an unknown task id and an out-of-scope tool are refused here,
and `brief()` builds an agent's context from its own task and its own skill files
alone.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import resources as resources_mod
from .persona_names import canonical_persona

REPO_ROOT = Path(__file__).resolve().parent.parent
try:
    _CONFIG_DIR = resources_mod.asset_dir("config")
except FileNotFoundError:
    _CONFIG_DIR = REPO_ROOT / "config"
try:
    SKILLS_DIR = resources_mod.asset_dir("skills")
except FileNotFoundError:
    SKILLS_DIR = REPO_ROOT / "skills"
DEFAULT_ROSTER = _CONFIG_DIR / "agents.yaml"

OWNER = "owner"
KINDS = ("model", "utility", "sentinel")
PERSONAS = ("nebula", "sparky")
VERIFIER_TOOL = "verifier_gate.verify_artifact"
POLICIES = ("refuse",)
GATEWAY_TOOLS = frozenset(
    {
        "ops_health",
        "ops_offload_compare",
        "ops_site_status",
        "ops_site_supervise",
        "ops_site_stop",
        "ops_orders_sync",
        "ops_orders_open",
        "ops_ledger_summary",
        "ops_ledger_record",
        "ops_notify",
        "ops_books",
        "ops_brief",
        "ops_backup",
        "ops_agents_roster",
        "ops_agents_task",
        "ops_agents_authorize",
        "ops_run_agent",
        "ops_offload_doctor",
        "ops_offload_run",
        "ops_margins",
        "ops_needs_owner_list",
        "ops_needs_owner_resolve",
        "ops_needs_owner_notify",
        "ops_quote",
    }
)


class RosterError(ValueError):
    """The roster is missing, malformed, or names something that does not exist."""


# --------------------------------------------------------------------------
# Types
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Task:
    id: str
    trigger: str
    tools: tuple[str, ...]
    done_when: str
    escalate_when: str = ""
    # A task may own the verifier for the artifacts it *may* return without
    # owing one every turn: the switchboard verifies a delegated script but a
    # routing sentence has nothing to check. False means "gate what appears,
    # but prose is a complete answer". Default True keeps code tasks strict.
    requires_artifact: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "trigger": self.trigger,
            "tools": list(self.tools),
            "done_when": self.done_when,
            "escalate_when": self.escalate_when,
            "requires_artifact": self.requires_artifact,
        }


@dataclass(frozen=True)
class Agent:
    name: str
    display_name: str
    kind: str
    model: str
    status: str
    persona_scope: tuple[str, ...]
    mandate: str
    tools: frozenset[str]
    skills: tuple[str, ...]
    escalation: str
    max_attempts: int
    tasks: tuple[Task, ...]
    requires: tuple[str, ...] = ()
    notes: str = ""

    def task(self, task_id: str) -> Task:
        for task in self.tasks:
            if task.id == task_id:
                return task
        known = ", ".join(t.id for t in self.tasks) or "none"
        raise RosterError(f"{self.name} has no task '{task_id}' (known: {known})")

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "kind": self.kind,
            "model": self.model,
            "status": self.status,
            "persona_scope": list(self.persona_scope),
            "mandate": self.mandate,
            "tools": sorted(self.tools),
            "skills": list(self.skills),
            "escalation": self.escalation,
            "max_attempts": self.max_attempts,
            "tasks": [t.as_dict() for t in self.tasks],
            "requires": list(self.requires),
        }


@dataclass(frozen=True)
class Roster:
    version: str
    agents: dict[str, Agent] = field(default_factory=dict)
    owner_only: frozenset[str] = frozenset()
    unknown_task: str = "refuse"

    def get(self, name: str) -> Agent:
        agent = self.agents.get(name)
        if agent is None:
            known = ", ".join(sorted(self.agents)) or "none"
            raise RosterError(f"unknown agent '{name}' (known: {known})")
        return agent

    def owner_of(self, task_id: str) -> Agent | None:
        for agent in self.agents.values():
            if any(task.id == task_id for task in agent.tasks):
                return agent
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "owner_only_tools": sorted(self.owner_only),
            "agents": [agent.as_dict() for agent in self.agents.values()],
        }


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------
def _yaml():
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise RosterError("PyYAML is required to read config/agents.yaml") from exc
    return yaml


def _text(spec: dict[str, Any], key: str, where: str) -> str:
    value = spec.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RosterError(f"{where} is missing a non-empty '{key}'")
    return value.strip()


def _strings(spec: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = spec.get(key, [])
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RosterError(f"{where}.{key} must be a list of strings")
    return tuple(item for item in value)


def _parse_task(raw: Any, where: str) -> Task:
    if not isinstance(raw, dict):
        raise RosterError(f"{where} must be a mapping")
    task_id = _text(raw, "id", where)
    return Task(
        id=task_id,
        trigger=_text(raw, "trigger", f"{where}[{task_id}]"),
        tools=_strings(raw, "tools", f"{where}[{task_id}]"),
        done_when=_text(raw, "done_when", f"{where}[{task_id}]"),
        escalate_when=str(raw.get("escalate_when") or ""),
        requires_artifact=raw.get("requires_artifact", True) is not False,
    )


def _parse_agent(name: str, raw: Any, defaults: dict[str, Any]) -> Agent:
    where = f"agents.{name}"
    if not isinstance(raw, dict):
        raise RosterError(f"{where} must be a mapping")
    kind = str(raw.get("kind", "model"))
    if kind not in KINDS:
        raise RosterError(f"{where}.kind must be one of {', '.join(KINDS)}")
    tasks_raw = raw.get("tasks")
    if not isinstance(tasks_raw, list) or not tasks_raw:
        raise RosterError(f"{where} must declare at least one task")
    tasks = tuple(_parse_task(item, f"{where}.tasks") for item in tasks_raw)
    personas = tuple(canonical_persona(p) for p in _strings(raw, "persona_scope", where)) or PERSONAS
    for persona in personas:
        if persona not in PERSONAS:
            raise RosterError(f"{where}.persona_scope has unknown persona '{persona}'")
    return Agent(
        name=name,
        display_name=str(raw.get("display_name") or name),
        kind=kind,
        model=str(raw.get("model") or "none"),
        status=str(raw.get("status") or "unknown"),
        persona_scope=personas,
        mandate=_text(raw, "mandate", where),
        tools=frozenset(_strings(raw, "tools", where)),
        skills=_strings(raw, "skills", where),
        escalation=str(raw.get("escalation") or defaults.get("escalation") or OWNER),
        max_attempts=int(raw.get("max_attempts", defaults.get("max_attempts", 1))),
        tasks=tasks,
        requires=_strings(raw, "requires", where),
        notes=str(raw.get("notes") or ""),
    )


def _extend(items: list[Any], extra: Any, insert_after: str | None, key) -> list[Any]:
    """Append overlay entries, or insert them at a named point in the base list."""
    out = list(items)
    seen = {key(item) for item in out}
    additions = [item for item in (extra or []) if key(item) not in seen]
    if not additions:
        return out
    if insert_after and insert_after in seen:
        position = next(
            index + 1 for index, item in enumerate(out) if key(item) == insert_after
        )
        out[position:position] = additions
    else:
        out.extend(additions)
    return out


def _merge_agents(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Extend base agents with the shop overlay; leave other agents untouched."""
    merged = dict(base)
    for name, spec in overlay.items():
        if name not in merged:
            current = dict(spec)
            after = str(current.get("insert_after") or "")
            if after in merged:
                ordered: dict[str, Any] = {}
                for key, value in merged.items():
                    ordered[key] = value
                    if key == after:
                        ordered[name] = current
                merged = ordered
            else:
                merged[name] = current
            continue
        current = dict(merged[name])
        current["tools"] = _extend(
            current.get("tools") or [], spec.get("tools") or [], None, str
        )
        current["skills"] = _extend(
            current.get("skills") or [],
            spec.get("skills") or [],
            spec.get("skills_after"),
            str,
        )
        current["tasks"] = _extend(
            current.get("tasks") or [],
            spec.get("tasks") or [],
            spec.get("tasks_after"),
            lambda task: str(task.get("id")) if isinstance(task, dict) else str(task),
        )
        for overlay_task in spec.get("tasks") or []:
            if not isinstance(overlay_task, dict):
                continue
            task_id = str(overlay_task.get("id") or "")
            for base_task in current["tasks"]:
                if isinstance(base_task, dict) and str(base_task.get("id") or "") == task_id:
                    base_task["tools"] = list(dict.fromkeys([
                        *overlay_task.get("tools", []),
                        *base_task.get("tools", []),
                    ]))
        mandate = str(current.get("mandate") or "")
        for old, new in (spec.get("mandate_replace") or {}).items():
            mandate = mandate.replace(str(old), str(new))
        if mandate:
            current["mandate"] = mandate
        merged[name] = current
    return merged


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise RosterError(f"roster not found: {path}")
    raw = _yaml().safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RosterError(f"{path} did not contain a mapping")
    return raw


def load_roster(path: str | Path | None = None) -> Roster:
    target = Path(path) if path else DEFAULT_ROSTER
    raw = _load_yaml_mapping(target)
    from . import plugin_data

    if path is None:
        for overlay_path in plugin_data.files(plugin_data.AGENTS):
            overlay = _load_yaml_mapping(overlay_path)
            overlay_agents = overlay.get("agents") or {}
            if isinstance(overlay_agents, dict) and overlay_agents:
                raw["agents"] = _merge_agents(raw.get("agents") or {}, overlay_agents)
            overlay_policy = overlay.get("policy") or {}
            if isinstance(overlay_policy, dict):
                policy = dict(raw.get("policy") or {})
                for key, value in overlay_policy.items():
                    if key == "owner_only_tools":
                        policy[key] = _extend(
                            policy.get(key) or [], value, None, str
                        )
                    else:
                        policy[key] = value
                raw["policy"] = policy
    agents_raw = raw.get("agents")
    if not isinstance(agents_raw, dict) or not agents_raw:
        raise RosterError(f"{target} declares no agents")

    defaults = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    agents = {
        name: _parse_agent(name, spec, defaults or {}) for name, spec in agents_raw.items()
    }
    seen: dict[str, str] = {}
    for agent in agents.values():
        for task in agent.tasks:
            if task.id in seen:
                raise RosterError(
                    f"task id '{task.id}' is declared by both '{seen[task.id]}' and '{agent.name}'"
                )
            seen[task.id] = agent.name

    policy = raw.get("policy") if isinstance(raw.get("policy"), dict) else {}
    unknown_task = str(policy.get("unknown_task") or "refuse")
    if unknown_task not in POLICIES:
        raise RosterError(f"policy.unknown_task '{unknown_task}' is not supported")
    owner_only = frozenset(
        str(item) for item in (policy.get("owner_only_tools") or []) if isinstance(item, str)
    )
    return Roster(
        version=str(raw.get("version") or "unversioned"),
        agents=agents,
        owner_only=owner_only,
        unknown_task=unknown_task,
    )


# --------------------------------------------------------------------------
# Skills
# --------------------------------------------------------------------------
def skill_path(agent: str, skill: str, skills_dir: str | Path | None = None) -> Path:
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    base = root / agent / f"{skill}.md"
    if base.is_file():
        return base
    from . import plugin_data
    for folder in plugin_data.dirs(plugin_data.SKILLS):
        candidate = folder / agent / f"{skill}.md"
        if candidate.is_file():
            return candidate
    return base


def load_skill(path: str | Path) -> tuple[dict[str, Any], str]:
    """Split a skill file into its frontmatter and its body."""
    target = Path(path)
    if not target.exists():
        raise RosterError(f"skill file not found: {target}")
    text = target.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise RosterError(f"{target} has no frontmatter block")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise RosterError(f"{target} has an unterminated frontmatter block")
    meta = _yaml().safe_load(parts[1]) or {}
    if not isinstance(meta, dict):
        raise RosterError(f"{target} frontmatter is not a mapping")
    return meta, parts[2].lstrip("\n")


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------
def authorize(
    roster: Roster,
    agent: str,
    task_id: str,
    tool: str | None = None,
) -> dict[str, Any]:
    """May this agent run this task, with this tool?

    Fails closed: an unknown agent, an unknown task, a tool outside the task and
    an owner-only tool are all refusals. The reason is machine-readable so a
    caller can hand the request back instead of guessing.
    """
    decision: dict[str, Any] = {
        "agent": agent,
        "task": task_id,
        "tool": tool,
        "allowed": False,
        "reason": "",
        "escalate_to": OWNER,
    }
    spec = roster.agents.get(agent)
    if spec is None:
        decision["reason"] = "unknown_agent"
        return decision
    decision["escalate_to"] = spec.escalation
    if not any(task.id == task_id for task in spec.tasks):
        decision["reason"] = "unknown_task"
        return decision
    if tool is None:
        decision["allowed"] = True
        decision["reason"] = "task_authorized"
        return decision
    task = spec.task(task_id)
    if tool in roster.owner_only:
        decision["reason"] = "owner_only_tool"
        decision["escalate_to"] = OWNER
        return decision
    if tool not in task.tools:
        decision["reason"] = "tool_not_in_task"
        return decision
    if tool not in spec.tools:
        decision["reason"] = "tool_not_in_agent"
        return decision
    decision["allowed"] = True
    decision["reason"] = "tool_authorized"
    return decision


def brief(roster: Roster, agent: str, task_id: str, skills_dir: str | Path | None = None) -> str:
    """The whole instruction set for one agent running one task. Nothing else.

    This is what Hermes is given. An agent never receives another agent's skill
    file, task list or tool permissions, so "do not roam" is a property of the
    prompt's construction rather than a sentence in it.
    """
    spec = roster.get(agent)
    task = spec.task(task_id)
    lines = [
        f"# {spec.display_name} ({spec.name})",
        "",
        (
            f"model: {spec.model} ({spec.status}) · attempts: {spec.max_attempts} · "
            f"escalate to: {spec.escalation}"
        ),
        "",
        "## Mandate",
        spec.mandate,
        "",
        "## Boundaries",
        f"- You are running exactly one task: `{task.id}`.",
        "- Allowed tools for this task: "
        + (", ".join(f"`{tool}`" for tool in task.tools) or "none — this agent observes only"),
        (
            "- Anything else is refused. Reply with `refuse: <reason>` and hand the "
            f"request to `{spec.escalation}`."
        ),
    ]
    if roster.owner_only:
        lines.append(
            "- Owner-only tools, never callable by an agent: "
            + ", ".join(f"`{tool}`" for tool in sorted(roster.owner_only))
        )
    lines += [
        f"- Personas you may speak as: {', '.join(spec.persona_scope)}.",
        "",
        f"## Task: {task.id}",
        f"Trigger: {task.trigger}",
        f"Done when: {task.done_when}",
    ]
    if task.escalate_when:
        lines.append(f"Escalate when: {task.escalate_when}")
    lines += ["", "## Skills", ""]
    included = 0
    for skill in spec.skills:
        meta, body = load_skill(skill_path(spec.name, skill, skills_dir))
        declared = meta.get("tasks") or []
        if task.id in declared:
            included += 1
            lines += [f"### {skill}", "", body.strip(), ""]
    if not included:
        lines += ["_No skill file claims this task. Do not improvise a procedure._", ""]
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------
# Lint (CI + bootstrap)
# --------------------------------------------------------------------------
def default_known_tools() -> frozenset[str]:
    """Every tool a model agent could legitimately name.

    Imported lazily: `mcp_servers.ops_gateway` imports this module, so a
    module-level import here would be circular.
    """
    from mcp_servers import sqlite_memory, system_health

    from . import plugin_api

    tools = (
        frozenset(sqlite_memory.TOOLS)
        | frozenset(system_health.TOOLS)
        | {VERIFIER_TOOL}
    )
    shop = plugin_api.provided("shop_site")
    if shop is None or any(plugin_api.provided(name) is None for name in shop.GATEWAY_REQUIRES):
        return tools | GATEWAY_TOOLS
    ops_gw = plugin_api.provided("ops_gateway")
    if ops_gw is None:
        return tools | GATEWAY_TOOLS

    return tools | frozenset(ops_gw.TOOLS)


def pending_requirements(roster: Roster) -> list[str]:
    """Modules a declared skill needs but the repo does not have yet."""
    pending: list[str] = []
    for agent in roster.agents.values():
        for relative in agent.requires:
            if not (REPO_ROOT / relative).exists():
                pending.append(f"{agent.name}: {relative}")
    return pending


def _display(path: Path) -> str:
    """Repo-relative when possible; the caller may lint a directory outside it."""
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def lint(
    roster: Roster,
    *,
    skills_dir: str | Path | None = None,
    known_tools: frozenset[str] | None = None,
) -> list[str]:
    """Every disagreement between the contract, the skill files and the tools.

    Returns a list of problems; empty means the roster is consistent. It never
    raises, so a caller can print all of them at once.
    """
    problems: list[str] = []
    tools = default_known_tools() if known_tools is None else known_tools
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    declared: set[Path] = set()

    for agent in roster.agents.values():
        where = f"agents.{agent.name}"
        if not agent.tasks:
            problems.append(f"{where}: no tasks")
        if not agent.skills:
            problems.append(f"{where}: no skills — the agent has no procedure")
        if agent.escalation != OWNER:
            target = roster.agents.get(agent.escalation)
            if target is None:
                problems.append(f"{where}.escalation: '{agent.escalation}' is not an agent or 'owner'")
            elif target.name == agent.name:
                problems.append(f"{where}.escalation: an agent cannot escalate to itself")
        for tool in sorted(agent.tools):
            if tool in roster.owner_only:
                problems.append(f"{where}.tools: '{tool}' is owner-only")
            if tool not in tools:
                problems.append(f"{where}.tools: '{tool}' is not a known tool")
        for task in agent.tasks:
            for tool in task.tools:
                if tool not in agent.tools:
                    problems.append(
                        f"{where}.tasks[{task.id}]: tool '{tool}' is not in the agent's tool list"
                    )

        for skill in agent.skills:
            path = skill_path(agent.name, skill, root)
            declared.add(path.resolve() if path.exists() else path)
            if not path.exists():
                problems.append(f"{where}.skills: missing {_display(path)}")
                continue
            try:
                meta, body = load_skill(path)
            except RosterError as exc:
                problems.append(str(exc))
                continue
            if str(meta.get("skill") or "") != skill:
                problems.append(f"{path.name}: frontmatter skill must be '{skill}'")
            if str(meta.get("agent") or "") != agent.name:
                problems.append(f"{path.name}: frontmatter agent must be '{agent.name}'")
            if not body.strip():
                problems.append(f"{path.name}: empty procedure body")
            if not str(meta.get("stop_when") or "").strip():
                problems.append(f"{path.name}: frontmatter needs a 'stop_when'")
            task_ids = meta.get("tasks") or []
            if not isinstance(task_ids, list) or not task_ids:
                problems.append(f"{path.name}: frontmatter must list at least one task id")
                task_ids = []
            owned = {task.id for task in agent.tasks}
            for task_id in task_ids:
                if task_id not in owned:
                    problems.append(f"{path.name}: task '{task_id}' is not {agent.name}'s")
            for tool in meta.get("tools") or []:
                if tool in roster.owner_only:
                    problems.append(f"{path.name}: '{tool}' is owner-only")
                elif tool not in agent.tools:
                    problems.append(f"{path.name}: tool '{tool}' is not in {agent.name}'s tool list")

    scan_roots = [root]
    from . import plugin_data
    if skills_dir is None:
        scan_roots.extend(plugin_data.dirs(plugin_data.SKILLS))
    for scan_root in scan_roots:
        if scan_root.is_dir():
            for path in sorted(scan_root.glob("*/*.md")):
                if path.name == "SKILL.md":
                    continue
                if path.resolve() not in declared:
                    problems.append(
                        f"{_display(path)}: skill file is not declared in the roster"
                    )
    return problems
