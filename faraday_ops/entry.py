"""The process entrypoint: give a shell the credentials the units already have.

The timer units load `~/.config/faraday/secrets.env` through `EnvironmentFile=`,
so `faraday check` under systemd can send an alert. The same command typed by a
person had an empty environment, printed the alert to a terminal nobody was
reading, and said delivery was not configured. Two behaviours for one command is
how an operator learns not to trust either.

This loads the same file the units load before the CLI runs. A real environment
variable still wins, which is also what systemd does (`Environment=` over
`EnvironmentFile=`), so a one-off `VAR=... faraday check` keeps working.

The file is an absolute path outside `FARADAY_HOME`, so a test that spawns
`python -m faraday_ops` would otherwise inherit the owner's live credentials and
send real alerts. `FARADAY_SECRETS_FILE` redirects hydration to another file;
the suite points it at a path that does not exist.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from . import binpath
from . import childenv
from . import color as color_mod
from . import config as config_mod
from .cli import main as cli_main

DEFAULT_SECRETS = "~/.config/faraday/secrets.env"
SECRETS_FILE_ENV = "FARADAY_SECRETS_FILE"


def secrets_path(cfg: dict[str, Any] | None = None) -> Path:
    """The configured secrets file, with the same fallback `offload` uses.

    `FARADAY_SECRETS_FILE` wins, so a test, a drill or a second install can
    point hydration at its own file instead of this machine's live one.
    """
    override = os.environ.get(SECRETS_FILE_ENV)
    configured = override or (
        config_mod.get(cfg, "offload", "secrets_file", default=DEFAULT_SECRETS)
        if cfg is not None
        else DEFAULT_SECRETS
    )
    candidate = Path(str(configured)).expanduser()
    return candidate if candidate.is_absolute() else config_mod.REPO_ROOT / candidate


def read(path: Path) -> dict[str, str]:
    """KEY=VALUE pairs. A missing or unreadable file is simply no pairs."""
    try:
        text = path.read_text(encoding="utf-8")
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


def hydrate(path: Path | None = None, *, environ: dict[str, str] | None = None) -> list[str]:
    """Add variables the process is missing. Returns the names added, never values."""
    env = os.environ if environ is None else environ
    added: list[str] = []
    for key, value in read(path or secrets_path()).items():
        if key in env or not value:
            continue
        env[key] = value
        added.append(key)
    # Helper children (the eye, hooks) drop these; providers get their own
    # allowlist from `offload.child_env`.
    childenv.HYDRATED.update(added)
    return added


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    # One colour decision per process, exported to Rich and child processes
    # before anything can write a style or ask argparse for help.
    color_mod.apply(*color_mod.from_argv(args))
    # An installed distribution has no checkout's config beside site-packages,
    # so `faraday --version` and `--help` must not depend on one. Commands that
    # need it still get a clean ConfigError from the CLI, not a traceback here.
    try:
        cfg: dict[str, Any] | None = config_mod.load()
    except config_mod.ConfigError:
        cfg = None
    hydrate(secrets_path(cfg))
    # A service or launcher PATH lacks ~/.local/bin and npm's folder, where
    # `claude` and `agy` install; without this the App calls them not installed.
    binpath.extend_path()
    return cli_main(args)
