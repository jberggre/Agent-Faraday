"""Config loading and node path resolution.

`config/config.yaml` is the single source of truth. This module turns it into the
small typed things the rest of the package wants, and keeps every path resolvable
on a workstation as well as on the hub.
"""
from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import resources as _resources
from . import plugin_api
from .persona_names import migrate_config

REPO_ROOT = Path(__file__).resolve().parent.parent
# The shipped file: config/config.example.yaml in a checkout (a clone never carries the
# machine's own config.yaml), config.yaml in a staged bundle.
DEFAULT_CONFIG = _resources.default_config_file()
DATA_DIR_ENV = "FARADAY_DATA_DIR"

def __getattr__(name: str) -> Any:
    """Resolve the shop's config names against the active registry on demand."""
    if name not in (
        "PUBLIC_SECTION",
        "SITE_DESCRIPTION",
        "SITE_LABEL",
        "PUBLIC_URL_SETTING",
    ):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    exts = plugin_api.active().site_extensions
    ext = next(iter(exts.values())) if exts else None
    if name == "PUBLIC_SECTION":
        return getattr(ext, "section", None) if ext is not None else None
    if name == "SITE_DESCRIPTION":
        return ext.description if ext is not None else "Site"
    if name == "SITE_LABEL":
        return ext.label if ext is not None else "site"
    section = ext.section if ext is not None else None
    return f"{section}.public_url" if section else "the public site URL"


class ConfigError(RuntimeError):
    """The config file is missing, unreadable, or missing a required key."""


@dataclass
class SiteConfig:
    command: Sequence[str]
    cwd: str | Path | None = None
    url: str = "http://127.0.0.1:8123/"
    startup_timeout_s: float = 45.0
    probe_interval_s: float = 1.0
    max_restarts: int = 3
    backoff_s: float = 10.0
    backoff_max_s: float = 300.0
    log_path: str | Path | None = None
    # When set, this unit is the site's owner (systemd starts and stops it).
    # The supervisor then probes the unit instead of spawning a second node.
    unit: str = ""

    def __post_init__(self) -> None:
        if not list(self.command):
            raise ValueError("site command must not be empty")


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Merge `over` into a copy of `base`: nested dicts merge key by key, the
    overlay wins on conflicts; lists and scalars are replaced, never merged."""
    merged = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise ConfigError("PyYAML is required to read config/config.yaml") from exc

    target = Path(path) if path else DEFAULT_CONFIG
    if not target.exists():
        raise ConfigError(f"config not found: {target}")
    try:
        loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigError(f"could not parse {target}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"{target} did not contain a mapping")
    migrate_config(loaded)
    # The owner's private settings live in <FARADAY_HOME>/config.yaml and are
    # laid over the public default, never written back into the repo. The
    # overlay applies only when the target *is* the default config, so an
    # explicit other file is loaded exactly as written.
    from . import paths as _paths

    overlay = _paths.home() / "config.yaml"
    if Path(target).resolve() == Path(DEFAULT_CONFIG).resolve() and overlay.exists():
        try:
            overlay_data = yaml.safe_load(overlay.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ConfigError(f"could not parse overlay {overlay}: {exc}") from exc
        if not isinstance(overlay_data, dict):
            raise ConfigError(f"{overlay} did not contain a mapping")
        migrate_config(overlay_data)
        loaded = _deep_merge(loaded, overlay_data)
        loaded["_overlay_path"] = str(overlay)
    # The path is carried so a supervised child can be handed the *same* config
    # the parent loaded. It is metadata, not a setting, and nothing writes it back.
    loaded["_source_path"] = str(target)
    return loaded


def get(cfg: dict[str, Any], *keys: str, default: Any = None) -> Any:
    node: Any = cfg
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def public_site(cfg: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """A setting from the public-site section; `default` when no pack names one."""
    exts = plugin_api.active().site_extensions
    ext = next(iter(exts.values())) if exts else None
    public_section = ext.section if ext is not None else None
    if public_section is None:
        return default
    return get(cfg, public_section, *keys, default=default)


def require(cfg: dict[str, Any], *keys: str) -> Any:
    value = get(cfg, *keys, default=None)
    if value is None:
        raise ConfigError(f"config is missing {'.'.join(keys)}")
    return value


def data_dir(cfg: dict[str, Any]) -> Path:
    """Where Faraday keeps its own databases.

    FARADAY_DATA_DIR wins; then the directory of the configured knowledge.db;
    then a repo-local data/ in a source checkout, or `<FARADAY_HOME>/data`
    when the package is installed.
    """
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override).expanduser()
    sqlite_path = get(cfg, "storage", "sqlite_path")
    if isinstance(sqlite_path, str) and sqlite_path:
        candidate = Path(sqlite_path).expanduser().parent
        if candidate.is_dir():
            return candidate
    if (REPO_ROOT / "pyproject.toml").is_file():
        # A source checkout keeps its development data beside the code.
        return REPO_ROOT / "data"
    # Installed: REPO_ROOT is site-packages, which is no place for databases.
    from . import paths

    return paths.home() / "data"


def ledger_path(cfg: dict[str, Any]) -> Path:
    return data_dir(cfg) / "faraday.db"


def order_book_path(cfg: dict[str, Any]) -> Path:
    return data_dir(cfg) / "faraday.db"


def site_config_or_none(cfg: dict[str, Any]) -> SiteConfig | None:
    """Return SiteConfig if operator.site is present, else None."""
    site = get(cfg, "operator", "site", default=None)
    if site is None:
        return None
    if not isinstance(site, dict):
        raise ConfigError("operator.site must be a mapping")
    return SiteConfig(
        command=list(site.get("command") or []),
        cwd=site.get("cwd"),
        url=str(site.get("url", "http://127.0.0.1:8123/")),
        startup_timeout_s=float(site.get("startup_timeout_s", 45)),
        max_restarts=int(site.get("max_restarts", 3)),
        backoff_s=float(site.get("backoff_s", 10)),
        backoff_max_s=float(site.get("backoff_max_s", 300)),
        log_path=site.get("log_path"),
        unit=str(site.get("unit") or ""),
    )


def site_config(cfg: dict[str, Any]) -> SiteConfig:
    result = site_config_or_none(cfg)
    if result is None:
        raise ConfigError("no site configured: add operator.site to ~/.faraday/config.yaml")
    return result


def health_specs(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Derive the checks from the operator section instead of duplicating them."""
    exts = plugin_api.active().site_extensions
    ext = next(iter(exts.values())) if exts else None
    specs: list[dict[str, Any]] = []
    site = get(cfg, "operator", "site", default={}) or {}
    if site.get("url"):
        specs.append({"kind": "http", "url": site["url"], "expect_status": 200})
    if site.get("cwd"):
        cwd = Path(str(site["cwd"]))
        specs.append({"kind": "disk", "path": str(cwd), "warn_pct": 85, "crit_pct": 95})
        if ext is not None and ext.health_specs is not None:
            specs.extend(ext.health_specs(cwd))
    backup = get(cfg, "backup", default={}) or {}
    if isinstance(backup, dict) and backup:
        # The directory defaults to the same one `backup --state` writes, so a
        # config that only sets the age limit still watches the real snapshots.
        specs.append(
            {
                "kind": "snapshot",
                "path": str(backup.get("dir") or (data_dir(cfg) / "backups")),
                "max_age_hours": float(backup.get("max_age_hours", 36)),
            }
        )
    daemon = get(cfg, "daemon", default={}) or {}
    if isinstance(daemon, dict) and daemon:
        # The loop rewrites this file every beat. A daemon that hangs keeps its
        # unit `active` and stops working, so the sweep reads the stamp instead
        # of asking the manager whether the service is up.
        from . import daemon as daemon_mod

        try:
            loop_s = float(daemon.get("loop_interval_s", 60) or 60)
        except (TypeError, ValueError):
            loop_s = 60.0
        specs.append(
            {
                "kind": "daemon",
                "path": str(daemon_mod.state_path(cfg)),
                "max_age_s": max(120.0, loop_s * 3.0),
            }
        )
    public_url = public_site(cfg, "public_url")
    if isinstance(public_url, str) and public_url.startswith("https://"):
        host = urlparse(public_url).hostname
        if host:
            specs.append({"kind": "tls", "host": host, "warn_days": 21, "crit_days": 7})
    # Every site Faraday built and registered is watched the same way.
    from . import sites as sites_mod

    specs.extend(sites_mod.health_specs())
    return specs


def telegram_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    telegram = get(cfg, "operator", "telegram", default={}) or {}
    return {
        "token_env": str(telegram.get("env_token", "FARADAY_TELEGRAM_TOKEN")),
        "chat_env": str(telegram.get("env_chat_id", "FARADAY_TELEGRAM_CHAT_ID")),
        "persona": str(telegram.get("infra_persona", "nebula")),
        "dedupe_window_s": float(telegram.get("dedupe_window_s", 1800)),
    }
