"""Working folders, the child environment and the secrets file for helper runs."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import config as config_mod
from .offload_config import OffloadError, Provider, _offload_cfg

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_SECRETS_FILE = "~/.config/faraday/secrets.env"

# Everything the child may inherit unless its provider entry adds more. Secrets
# are absent by construction: this is an allowlist, so a new FARADAY_* variable
# is not leaked to a third-party agent the day it is added.
BASE_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "TERM",
    "SYSTEMROOT",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)


def _cwd_roots(cfg: dict[str, Any]) -> list[Path]:
    configured = _offload_cfg(cfg).get("cwd_roots") or ["."]
    roots: list[Path] = []
    for entry in configured:
        candidate = Path(str(entry)).expanduser()
        roots.append(candidate if candidate.is_absolute() else (REPO_ROOT / candidate))
    return [root.resolve() for root in roots]


def resolve_cwd(cfg: dict[str, Any], cwd: str | None = None) -> Path:
    """A working directory inside the roots the owner allowed, or a refusal."""
    target = Path(cwd).expanduser() if cwd else REPO_ROOT
    if not target.is_absolute():
        target = REPO_ROOT / target
    target = target.resolve()
    roots = _cwd_roots(cfg)
    if not any(target == root or target.is_relative_to(root) for root in roots):
        allowed = ", ".join(str(root) for root in roots)
        raise OffloadError(
            f"cwd {target} is outside the allowed offload roots ({allowed}). "
            f"Add it to offload.cwd_roots deliberately; the {config_mod.SITE_LABEL} is not one by default."
        )
    if not target.is_dir():
        raise OffloadError(f"cwd {target} is not a directory")
    return target


def safe_env(provider: Provider | None = None, base: dict[str, str] | None = None) -> dict[str, str]:
    """The child's whole environment: allowlisted, never inherited wholesale."""
    source = base if base is not None else os.environ
    allowed = set(BASE_ENV)
    if provider is not None:
        allowed.update(provider.env_allow)
    return {key: value for key, value in source.items() if key in allowed}


def secrets_path(cfg: dict[str, Any]) -> Path:
    """Where this machine's provider credentials live. Outside the repo by default."""
    configured = _offload_cfg(cfg).get("secrets_file") or DEFAULT_SECRETS_FILE
    candidate = Path(str(configured)).expanduser()
    return candidate if candidate.is_absolute() else (REPO_ROOT / candidate)


def read_secrets(cfg: dict[str, Any]) -> dict[str, str]:
    """KEY=VALUE pairs from the secrets file. A missing file simply means none.

    The file is machine-local (mode 600) because a key in `config.yaml` would be
    committed, and a key on argv would show up in `ps` and in a transcript.
    """
    try:
        text = secrets_path(cfg).read_text(encoding="utf-8")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key:
            found[key] = value.strip().strip("'\"")
    return found


def missing_env(
    provider: Provider,
    secrets: dict[str, str],
    base: dict[str, str] | None = None,
) -> list[str]:
    """Names this provider needs that neither the environment nor the file supplies."""
    source = os.environ if base is None else base
    available = set(source) | set(secrets)
    missing = [name for name in provider.env_allow if name not in available]
    for target, secret_key in provider.env_from:
        if target not in available and secret_key not in secrets:
            missing.append(secret_key)
    return missing
