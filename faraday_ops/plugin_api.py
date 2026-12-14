"""The plugin API: extend Faraday without it ever depending on the extension.

A plugin is a callable registered under the `faraday.plugins` entry-point group.
`load_plugins` calls its `setup(host)`; the host records what it contributes
(tools, commands, jobs, health checks). A plugin that fails to import or set up
is reported and contributes nothing: one broken extension must not stop
`faraday`, the daemon or the workbench. This is distinct from
`workbench/plugins.py`, which only reads manifests and never imports code.

`host.secret(name)` reads only `FARADAY_PLUGIN_<PLUGIN>__<NAME>` from the
environment, keyed on the entry-point name (a plugin cannot choose another's).
That is hygiene, not a sandbox: plugins run in this process and can read
`os.environ` directly, so only install plugins you trust.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ENTRY_POINT_GROUP = "faraday.plugins"

# Reserved built-in ids that a plugin may not register as a web tab or console view.
RESERVED_IDS: frozenset[str] = frozenset(
    {"home", "website", "network", "daemons", "automations", "agents",
     "providers", "logs", "settings", "customize", "connectors", "autonomy",
     "screen", "chat", "editor", "mcp", "plugins", "runs", "work"}
)

# Ids and names must match this pattern: starts with [a-z], then 1-31 alnum/hyphen.
ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,31}$")


def _norm(name: str) -> str:
    """One canonical spelling, so two names cannot share an environment key."""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(name)).strip("_").upper()


@dataclass(frozen=True)
class Plugin:
    name: str
    setup: Callable[[PluginHost], None]
    version: str = "0"


@dataclass(frozen=True)
class ToolEntry:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Callable[..., Any]
    kind: str
    plugin: str
    preview: Callable[..., Any] | None = None
    plan_cover: bool = False
    multi_target: bool = False


@dataclass(frozen=True)
class CommandEntry:
    name: str
    help: str
    handler: Callable[[list[str]], int]
    plugin: str
    policy: Callable[[list[str]], tuple[str, str] | None] | None = None


@dataclass(frozen=True)
class JobEntry:
    name: str
    fn: Callable[[], Any]
    interval_s: float
    plugin: str


@dataclass(frozen=True)
class CheckEntry:
    name: str
    fn: Callable[[], dict[str, Any]]
    plugin: str


@dataclass(frozen=True)
class VerifierEntry:
    language: str
    suffix: str
    check: Callable[[Path, str], list[Any]]
    plugin: str
    aliases: tuple[str, ...] = ()
    code_suffixes: tuple[str, ...] = ()
    informational: tuple[str, ...] = ()
    publish: Callable[[str], dict[str, str]] | None = None


@dataclass(frozen=True)
class MadeKindEntry:
    suffix: str
    label: str
    plugin: str


@dataclass(frozen=True)
class SandboxBindEntry:
    path: Path
    env: dict[str, str]
    plugin: str


@dataclass(frozen=True)
class WebTabEntry:
    id: str
    title: str
    static_dir: Path
    api: Callable[..., Any] | None
    plugin: str


@dataclass(frozen=True)
class ConsoleViewEntry:
    id: str
    title: str
    factory: Callable[[], Any]
    plugin: str


@dataclass(frozen=True)
class ConfigSectionEntry:
    name: str
    schema: dict[str, Any]
    defaults: dict[str, Any]
    plugin: str


@dataclass(frozen=True)
class GoalSourceEntry:
    name: str
    measure: Callable[..., dict[str, Any]]
    agent: tuple[str, str] | None
    plugin: str
    with_graph: bool = False


@dataclass(frozen=True)
class DataDirEntry:
    path: Path
    plugin: str


@dataclass(frozen=True)
class RuleCategoryEntry:
    name: str
    plugin: str


@dataclass(frozen=True)
class SiteExtensionEntry:
    section: str
    description: str
    label: str
    config_echo: Any
    health_specs: Any
    panels: Any
    gap_weights: Any
    plugin: str


@dataclass(frozen=True)
class GatewayExtensionEntry:
    tools: tuple[str, ...]
    brief_fn: Any
    requires: tuple[str, ...]
    plugin: str


@dataclass(frozen=True)
class CliGroupEntry:
    register: Callable[[Any, Any], None]
    order_after: dict[str, str]
    plugin: str


@dataclass
class Registry:
    tools: dict[str, ToolEntry] = field(default_factory=dict)
    commands: dict[str, CommandEntry] = field(default_factory=dict)
    jobs: dict[str, JobEntry] = field(default_factory=dict)
    checks: dict[str, CheckEntry] = field(default_factory=dict)
    report: list[dict[str, Any]] = field(default_factory=list)
    web_tabs: dict[str, WebTabEntry] = field(default_factory=dict)
    console_views: dict[str, ConsoleViewEntry] = field(default_factory=dict)
    config_sections: dict[str, ConfigSectionEntry] = field(default_factory=dict)
    provides: dict[str, Any] = field(default_factory=dict)
    verifiers: dict[str, VerifierEntry] = field(default_factory=dict)
    made_kinds: dict[str, MadeKindEntry] = field(default_factory=dict)
    sandbox_binds: dict[str, SandboxBindEntry] = field(default_factory=dict)
    goal_sources: dict[str, GoalSourceEntry] = field(default_factory=dict)
    data_dirs: dict[str, DataDirEntry] = field(default_factory=dict)
    rule_categories: dict[str, RuleCategoryEntry] = field(default_factory=dict)
    site_extensions: dict[str, SiteExtensionEntry] = field(default_factory=dict)
    gateway_extensions: dict[str, GatewayExtensionEntry] = field(default_factory=dict)
    cli_colors: dict[str, Any] = field(default_factory=dict)
    site_supervisors: dict[str, Any] = field(default_factory=dict)
    brief_builders: dict[str, Any] = field(default_factory=dict)
    cli_groups: dict[str, CliGroupEntry] = field(default_factory=dict)
    research_backends: dict[str, Any] = field(default_factory=dict)
    work_sources: dict[str, Any] = field(default_factory=dict)
    orders_providers: dict[str, Any] = field(default_factory=dict)
    revenue_providers: dict[str, Any] = field(default_factory=dict)
    autonomy_extensions: dict[str, Any] = field(default_factory=dict)
    knowledge_extensions: dict[str, Any] = field(default_factory=dict)
    probe_extensions: dict[str, Any] = field(default_factory=dict)


class PluginError(RuntimeError):
    """A plugin asked for something the host refuses (a name clash, bad input)."""


class PluginHost:
    """What one plugin sees. Contributions are staged, merged only if setup succeeds."""

    def __init__(self, plugin: str, registry: Registry) -> None:
        self.plugin = plugin
        self._registry = registry
        self.conflicts: list[str] = []
        self.staged: dict[str, dict[str, Any]] = {
            "tools": {}, "commands": {}, "jobs": {}, "checks": {},
            "web_tabs": {}, "console_views": {}, "config_sections": {},
            "provides": {}, "verifiers": {}, "made_kinds": {}, "sandbox_binds": {},
            "goal_sources": {}, "data_dirs": {}, "rule_categories": {},
            "site_extensions": {}, "gateway_extensions": {},
            "cli_colors": {}, "site_supervisors": {}, "brief_builders": {},
            "cli_groups": {}, "research_backends": {}, "work_sources": {},
            "orders_providers": {}, "revenue_providers": {},
            "autonomy_extensions": {}, "knowledge_extensions": {},
            "probe_extensions": {},
        }

    def _stage(self, bucket: str, name: str, entry: Any) -> None:
        taken = getattr(self._registry, bucket)
        if name in taken or name in self.staged[bucket]:
            if bucket == "provides":
                owner = taken[name] if name in taken else self.plugin
                message = f"{bucket[:-1]} {name!r} is already registered by {owner}"
            else:
                owner = taken[name].plugin if name in taken else self.plugin
                message = f"{bucket[:-1]} {name!r} is already registered by {owner}"
            self.conflicts.append(message)  # recorded even if the plugin swallows the error
            raise PluginError(message)
        self.staged[bucket][name] = entry

    def tool(self, name: str, description: str, schema: dict[str, Any], handler: Callable[..., Any], kind: str = "read", preview: Callable[..., Any] | None = None, *, plan_cover: bool = False, multi_target: bool = False) -> None:
        if plan_cover and kind not in ("write", "shell"):
            raise PluginError(f"plan_cover is only for write or shell tools, not {kind!r}")
        if multi_target and not plan_cover:
            raise PluginError("multi_target needs plan_cover=True")
        self._stage("tools", name, ToolEntry(name, description, schema, handler, kind, self.plugin, preview, plan_cover, multi_target))

    def cli(
        self,
        name: str,
        help: str,
        handler: Callable[[list[str]], int],
        *,
        policy: Callable[[list[str]], tuple[str, str] | None] | None = None,
    ) -> None:
        self._stage("commands", name, CommandEntry(name, help, handler, self.plugin, policy))

    def job(self, name: str, fn: Callable[[], Any], interval_s: float) -> None:
        self._stage("jobs", name, JobEntry(name, fn, float(interval_s), self.plugin))

    def health(self, name: str, fn: Callable[[], dict[str, Any]]) -> None:
        self._stage("checks", name, CheckEntry(name, fn, self.plugin))

    def goal_source(self, name: str, measure_fn: Callable[..., dict[str, Any]], agent: tuple[str, str] | None = None, *, with_graph: bool = False) -> None:
        self._stage("goal_sources", name, GoalSourceEntry(name, measure_fn, agent, self.plugin, with_graph))

    def secret(self, name: str) -> str | None:
        key = f"FARADAY_PLUGIN_{_norm(self.plugin)}__{_norm(name)}"
        return os.environ.get(key) or None

    # -- plugin hooks --------------------------------------------------------

    def web_tab(
        self,
        id: str,
        title: str,
        static_dir: str | Path,
        api: Callable[..., Any] | None = None,
    ) -> None:
        if not ID_PATTERN.fullmatch(id):
            raise PluginError(f"id {id!r} does not match ^[a-z][a-z0-9-]{{1,31}}$")
        if id in RESERVED_IDS:
            raise PluginError(f"id {id!r} is a reserved built-in")
        if not title or len(title) > 40:
            raise PluginError(f"title must be 1-40 characters, got {len(title)}")
        path = Path(static_dir).resolve()
        if not path.is_dir():
            raise PluginError(f"static_dir {static_dir!r} is not an existing directory")
        if api is not None and not callable(api):
            raise PluginError(f"api must be callable, got {type(api).__name__}")
        self._stage("web_tabs", id, WebTabEntry(id, title, path, api, self.plugin))

    def console_view(
        self,
        id: str,
        title: str,
        factory: Callable[[], Any],
    ) -> None:
        if not ID_PATTERN.fullmatch(id):
            raise PluginError(f"id {id!r} does not match ^[a-z][a-z0-9-]{{1,31}}$")
        if id in RESERVED_IDS:
            raise PluginError(f"id {id!r} is a reserved built-in")
        if not title or len(title) > 40:
            raise PluginError(f"title must be 1-40 characters, got {len(title)}")
        if not callable(factory):
            raise PluginError(f"factory must be callable, got {type(factory).__name__}")
        self._stage("console_views", id, ConsoleViewEntry(id, title, factory, self.plugin))

    def config_section(
        self,
        name: str,
        schema: dict[str, Any],
        defaults: dict[str, Any] | None = None,
    ) -> None:
        if not ID_PATTERN.fullmatch(name):
            raise PluginError(f"name {name!r} does not match ^[a-z][a-z0-9-]{{1,31}}$")
        if not isinstance(schema, dict) or not isinstance(defaults if defaults is not None else {}, dict):
            raise PluginError("schema and defaults must be dicts")
        self._stage("config_sections", name, ConfigSectionEntry(name, schema, defaults or {}, self.plugin))

    def provide(self, name: str, obj: Any) -> None:
        """Provide a module or object under *name* for other code to find via provided()."""
        self._stage("provides", name, obj)

    def verifier(self, language: str, suffix: str, check_fn: Callable[[Path, str], list[Any]], *, aliases: tuple[str, ...] = (), code_suffixes: tuple[str, ...] = (), informational: tuple[str, ...] = (), publish: Callable[[str], dict[str, str]] | None = None) -> None:
        """Register a verifier for a new language."""
        for alias in aliases:
            if not alias:
                raise PluginError("an alias must not be empty")
        for name in informational:
            if not name:
                raise PluginError("an informational check name must not be empty")
        for extra in code_suffixes:
            if not extra.startswith(".") or len(extra) <= 1:
                raise PluginError(f"code suffix {extra!r} must start with a dot and be longer than one character")
        if publish is not None and not callable(publish):
            raise PluginError(f"publish must be callable, got {type(publish).__name__}")
        self._stage("verifiers", language, VerifierEntry(language, suffix, check_fn, self.plugin, tuple(a.lower() for a in aliases), tuple(s.lower() for s in code_suffixes), tuple(informational), publish))

    def made_kind(self, suffix: str, label: str) -> None:
        """Register a file suffix as a made-thing kind (e.g. ".demo")."""
        if not suffix.startswith(".") or not suffix[1:].islower():
            raise PluginError(f"suffix {suffix!r} must be lower-case and start with a dot")
        self._stage("made_kinds", suffix, MadeKindEntry(suffix, label, self.plugin))

    def data_dir(self, path: str | Path) -> None:
        """Register *path* as this plugin's data folder."""
        resolved = Path(path).resolve()
        if not resolved.is_dir():
            raise PluginError(f"data_dir {path!r} is not an existing directory")
        self._stage("data_dirs", self.plugin, DataDirEntry(resolved, self.plugin))

    def rule_category(self, name: str) -> None:
        """Register a new rule category name."""
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name):
            raise PluginError(f"rule category name {name!r} does not match ^[a-z][a-z0-9_]{{1,40}}$")
        from . import knowledge as _knowledge_mod
        if name in _knowledge_mod.RULE_CATEGORIES:
            raise PluginError(f"rule category {name!r} is already a core category")
        self._stage("rule_categories", name, RuleCategoryEntry(name, self.plugin))

    def sandbox_bind(self, path: Path, env: dict[str, str] | None = None) -> None:
        """Mount *path* read-only into the sandbox and set *env* variables."""
        key = str(path)
        self._stage("sandbox_binds", key, SandboxBindEntry(path, env or {}, self.plugin))

    def site_extension(
        self,
        section: str,
        *,
        description: str = "Site",
        label: str = "site",
        config_echo: Any = None,
        health_specs: Any = None,
        panels: Any = None,
        gap_weights: Any = None,
    ) -> None:
        """Register a site extension that contributes config, health, panels and gap weights."""
        self._stage("site_extensions", section, SiteExtensionEntry(
            section, description, label, config_echo, health_specs, panels, gap_weights, self.plugin,
        ))

    def gateway_extension(
        self,
        *,
        tools: tuple[str, ...] = (),
        brief_fn: Any = None,
        requires: tuple[str, ...] = (),
    ) -> None:
        """Register a gateway extension that contributes tools and a brief function."""
        self._stage("gateway_extensions", self.plugin, GatewayExtensionEntry(
            tools, brief_fn, requires, self.plugin,
        ))

    def cli_colors(self, commands: Iterable[str]) -> None:
        """Contribute command names that own their `--color` argument."""
        self._stage("cli_colors", self.plugin, frozenset(commands))

    def site_supervisor(self, cls: Any) -> None:
        """Contribute the site supervisor class."""
        self._stage("site_supervisors", self.plugin, cls)

    def brief_builder(self, fn: Callable[..., Any]) -> None:
        """Contribute a brief builder callable."""
        self._stage("brief_builders", self.plugin, fn)

    def cli_group(self, register_fn: Callable[[Any, Any], None], *, order_after: dict[str, str] | None = None) -> None:
        """Contribute a group of CLI commands and their help order."""
        self._stage("cli_groups", self.plugin, CliGroupEntry(register_fn, dict(order_after or {}), self.plugin))

    def research_backend(self, backend: Any) -> None:
        """Contribute a research backend module."""
        self._stage("research_backends", self.plugin, backend)

    def work_source(self, source: Any) -> None:
        """Contribute a work source (catalogue, margins or shop jobs)."""
        self._stage("work_sources", self.plugin, source)

    def orders_provider(self, provider: Any) -> None:
        """Contribute an orders provider module."""
        self._stage("orders_providers", self.plugin, provider)

    def revenue_provider(self, provider: Any) -> None:
        """Contribute a revenue provider module."""
        self._stage("revenue_providers", self.plugin, provider)

    def autonomy_extension(self, install_fn: Callable[[Any], None]) -> None:
        """Contribute an autonomy extension installer."""
        self._stage("autonomy_extensions", self.plugin, install_fn)

    def knowledge_extension(self, install_fn: Callable[[Any], None]) -> None:
        """Contribute a knowledge extension installer."""
        self._stage("knowledge_extensions", self.plugin, install_fn)

    def probe_extension(self, install_fn: Callable[[Any], None]) -> None:
        """Contribute a probe extension installer."""
        self._stage("probe_extensions", self.plugin, install_fn)


def discover() -> Iterable[Any]:
    from importlib.metadata import entry_points

    return list(entry_points(group=ENTRY_POINT_GROUP))


_active_registry: Registry | None = None
_in_active_load = False


def active() -> Registry:
    """Return the process-wide registry, loaded once with load_plugins({}) on first use."""
    global _active_registry, _in_active_load
    if _active_registry is None:
        if _in_active_load:
            return Registry()
        _in_active_load = True
        try:
            _active_registry = load_plugins({})
        finally:
            _in_active_load = False
    return _active_registry


def set_active(registry: Registry | None) -> None:
    """Replace the process-wide registry. None means load again on next use."""
    global _active_registry
    _active_registry = registry


def provided(name: str) -> Any | None:
    """Return the object provided by a plugin under *name*, or None."""
    return active().provides.get(name)


def load_plugins(cfg: dict[str, Any], entry_points: Iterable[Any] | None = None) -> Registry:
    """Load every plugin; a failure is one line in `report`, never an exception."""
    plugins_cfg = cfg.get("plugins") if isinstance(cfg, dict) and isinstance(cfg.get("plugins"), dict) else {}
    isolate_third_party = bool(plugins_cfg.get("isolate_third_party", False))
    trusted_names = {_norm(t) for t in plugins_cfg.get("trusted", ()) if str(t).strip()}
    sandbox_timeout = float(plugins_cfg.get("sandbox_timeout_s", 15.0))
    use_bwrap = bool(plugins_cfg.get("use_bwrap", False))
    extra_sys_path = tuple(plugins_cfg.get("sandbox_sys_path", ()))
    isolate_builtin = bool(plugins_cfg.get("isolate_builtin", False))

    registry = Registry()
    seen: dict[str, str] = {}
    for entry in list(entry_points) if entry_points is not None else list(discover()):
        name = str(getattr(entry, "name", "?"))
        entry_isolated = False
        try:
            key = _norm(name)
            if not key:
                raise PluginError("plugin name has no letters or digits")
            if key in seen:
                raise PluginError(f"name {name!r} collides with {seen[key]!r} (same environment key)")

            host = PluginHost(name, registry)
            should_isolate = isolate_third_party and key not in trusted_names
            if should_isolate:
                spec = getattr(entry, "value", None)
                if not isinstance(spec, str) or ":" not in spec.strip():
                    entry_isolated = True
                    raise PluginError("isolated plugin entry point must define a module:attr value")
                spec = spec.strip()
                if spec.startswith("faraday_ops.") and not isolate_builtin:
                    should_isolate = False
                else:
                    from .plugin_sandbox import SubprocessPluginProxy

                    entry_isolated = True
                    proxy = SubprocessPluginProxy(
                        name,
                        spec,
                        timeout_s=sandbox_timeout,
                        use_bwrap=use_bwrap,
                        extra_sys_path=extra_sys_path,
                    )
                    proxy.setup(host)

            if not should_isolate:
                plugin = entry.load()
                if not isinstance(plugin, Plugin):
                    raise PluginError("entry point did not load a faraday_ops.plugin_api.Plugin")
                # Identity is the entry-point name, never what the plugin says it is.
                plugin.setup(host)

            if host.conflicts:
                raise PluginError("; ".join(host.conflicts))
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - isolation includes SystemExit from a plugin
            report_row: dict[str, Any] = {"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            if entry_isolated:
                report_row["isolated"] = True
            registry.report.append(report_row)
            continue
        seen[key] = name
        for bucket, entries in host.staged.items():
            getattr(registry, bucket).update(entries)
        ok_row: dict[str, Any] = {"name": name, "ok": True, "error": ""}
        if entry_isolated:
            ok_row["isolated"] = True
        registry.report.append(ok_row)
    return registry
