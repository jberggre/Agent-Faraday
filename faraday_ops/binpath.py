"""Find helper CLIs in the owner's own bin folders, not only on the service's PATH.

A terminal's PATH comes from the login shell, which usually adds ~/.local/bin,
npm's global folder and nvm's node. A systemd user service, a desktop launcher
or cron gets a short PATH without them. Claude Code's native installer and the
Antigravity installer both put their launcher in ~/.local/bin, so the App said
Claude and Antigravity were not installed (and, being optional, hid them) while
`claude` and `agy` worked fine in a terminal.

`extend_path` appends the usual install folders that exist on this machine to
PATH once, at process start (`entry.main`). Appending keeps every folder already
on PATH first, so a system binary still wins over a same-named one in a user
folder. Every `shutil.which(provider.binary)` then agrees with the terminal, and
a helper run's child (`offload.child_env` copies PATH) can start what the App
shows as installed. Set FARADAY_KEEP_PATH=1 to leave PATH exactly as given.
"""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, MutableMapping
from pathlib import Path

KEEP_PATH_ENV = "FARADAY_KEEP_PATH"


def _npmrc_prefix(home: Path) -> str:
    """The `prefix=` line of ~/.npmrc, where `npm install -g` puts its launchers."""
    try:
        text = (home / ".npmrc").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "prefix":
            return value.strip().strip("'\"")
    return ""


def _expand(value: str, home: Path) -> Path:
    if value == "~" or value.startswith(("~/", "~\\")):
        return home / value[2:] if len(value) > 1 else home
    return Path(value)


def _version_key(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", name)) or (0,)


def _nvm_bins(home: Path, environ: MutableMapping[str, str]) -> list[Path]:
    root = Path(environ.get("NVM_DIR") or home / ".nvm") / "versions" / "node"
    try:
        versions = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return []
    versions.sort(key=lambda entry: _version_key(entry.name), reverse=True)
    return [entry / "bin" for entry in versions]


def system_bin_dirs(platform: str = sys.platform) -> list[str]:
    """Shared folders a short service PATH can also leave out."""
    if platform.startswith("win"):
        return []
    found = ["/opt/homebrew/bin"] if platform == "darwin" else []
    return found + ["/usr/local/bin", "/snap/bin"]


def user_bin_dirs(
    *,
    home: Path | None = None,
    environ: MutableMapping[str, str] | None = None,
    platform: str = sys.platform,
    system: Iterable[str] | None = None,
) -> list[str]:
    """The usual install folders for helper CLIs that exist here, best first."""
    env = os.environ if environ is None else environ
    base = Path(home) if home is not None else Path.home()
    candidates: list[Path] = [
        base / ".local" / "bin",  # Claude Code native installer, Antigravity, pipx, Hermes
        base / "bin",
        base / ".claude" / "local",  # Claude Code's older per-user install
    ]
    for prefix in (env.get("NPM_CONFIG_PREFIX", ""), _npmrc_prefix(base)):
        if prefix:
            folder = _expand(prefix, base)
            candidates.append(folder if platform.startswith("win") else folder / "bin")
    candidates.append(base / ".npm-global" / "bin")
    if env.get("NVM_BIN"):
        candidates.append(Path(env["NVM_BIN"]))
    candidates.extend(_nvm_bins(base, env))
    if env.get("PNPM_HOME"):
        candidates.append(Path(env["PNPM_HOME"]))
    candidates.extend(
        [
            base / ".local" / "share" / "pnpm",
            base / ".volta" / "bin",
            base / ".bun" / "bin",
        ]
    )
    if platform.startswith("win") and env.get("APPDATA"):
        candidates.append(Path(env["APPDATA"]) / "npm")
    shared = system_bin_dirs(platform) if system is None else system
    candidates.extend(Path(folder) for folder in shared)

    found: list[str] = []
    for folder in candidates:
        text = str(folder)
        if text not in found and folder.is_dir():
            found.append(text)
    return found


def extend_path(
    environ: MutableMapping[str, str] | None = None,
    *,
    home: Path | None = None,
    platform: str = sys.platform,
    system: Iterable[str] | None = None,
) -> list[str]:
    """Append the install folders missing from PATH. Returns the folders added."""
    env = os.environ if environ is None else environ
    if env.get(KEEP_PATH_ENV) == "1":
        return []
    current = [entry for entry in (env.get("PATH") or "").split(os.pathsep) if entry]
    normalized = {os.path.normcase(os.path.normpath(entry)) for entry in current}
    added: list[str] = []
    for folder in user_bin_dirs(home=home, environ=env, platform=platform, system=system):
        key = os.path.normcase(os.path.normpath(folder))
        if key in normalized:
            continue
        normalized.add(key)
        added.append(folder)
    if added:
        env["PATH"] = os.pathsep.join(current + added)
    return added
