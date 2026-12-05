"""Run git on the owner's side without running programs a repository names.

A repository's config can name programs git runs on ordinary read commands:
`core.fsmonitor`, hooks, clean/smudge/process filter drivers selected by
`.gitattributes`, `diff.<driver>.textconv`, `diff.external` and a signature
program for `log`. A sandboxed agent command can plant any of these (a nested
`.git`, or `git init` in a root that had none), so every git command Faraday
runs itself goes through here:

- system and global config, and system attributes, are not read;
- fsmonitor, hooks, an attributes file, signature display and optional locks
  are switched off on the command line;
- every filter and diff driver the repository's effective config defines is
  overridden with a no-op through ``GIT_CONFIG_COUNT`` (which, unlike ``-c``,
  accepts any driver name);
- when bubblewrap is usable, the command also runs in a read-only sandbox with
  no network, so a driver this list misses still cannot change anything.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import sandbox as sandbox_mod

SAFE_OPTIONS: tuple[str, ...] = (
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "log.showSignature=false",
)

_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_PAGER": "cat",
}


def base_env(inherited: Mapping[str, str] | None = None) -> dict[str, str]:
    """`inherited` (default: this process's environment) without GIT_*, hardened."""
    source = os.environ if inherited is None else inherited
    env = {name: value for name, value in source.items() if not name.startswith("GIT_")}
    env.update(_ENV)
    return env


def driver_overrides(config_z: str) -> dict[str, str]:
    """GIT_CONFIG_* entries neutralising every filter and diff driver named.

    `config_z` is the output of ``git config -z --get-regexp '^(filter|diff)\\.'``.
    """
    filters: list[str] = []
    diffs: list[str] = []
    external = False
    for record in config_z.split("\0"):
        key = record.split("\n", 1)[0]
        section, _, rest = key.partition(".")
        if key.lower() == "diff.external":
            external = True  # an empty program: a diff without --no-ext-diff stops instead of running it
        name, dot, _variable = rest.rpartition(".")
        if not dot or not name:
            continue
        section = section.lower()
        if section == "filter" and name not in filters:
            filters.append(name)
        elif section == "diff" and name not in diffs:
            diffs.append(name)
    pairs: list[tuple[str, str]] = [("diff.external", "")] if external else []
    for name in filters:
        pairs += [
            (f"filter.{name}.clean", "cat"),
            (f"filter.{name}.smudge", "cat"),
            (f"filter.{name}.process", ""),
            (f"filter.{name}.required", "false"),
        ]
    for name in diffs:
        pairs += [(f"diff.{name}.textconv", "cat"), (f"diff.{name}.command", "")]
    env = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for index, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def _run(
    argv: Sequence[str], env: dict[str, str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",  # a non-UTF-8 file name must come back as itself, not raise
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=env,
        check=False,
    )


def _toplevel(repo: Path, env: dict[str, str], timeout: float) -> Path | None:
    probe = _run(["git", *SAFE_OPTIONS, "-C", str(repo), "rev-parse", "--show-toplevel"], env, timeout)
    if probe.returncode != 0 or not probe.stdout.strip():
        return None
    return Path(probe.stdout.strip())


def environment(repo: Path, timeout: float = 10.0) -> dict[str, str]:
    """The hardened environment for git commands in `repo`, drivers neutralised."""
    env = base_env()
    listed = _run(
        ["git", *SAFE_OPTIONS, "-C", str(repo), "config", "-z", "--get-regexp", r"^(filter|diff)\."],
        env,
        timeout,
    )
    env.update(driver_overrides(listed.stdout or "" if listed.returncode == 0 else ""))
    return env


def run(
    argv: Sequence[str], repo: Path, *, timeout: float = 10.0, write: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run one git argv (``["git", ..., "-C", repo, ...]``) the safe way.

    `write=True` is for a command that changes the work tree or index (checkout, restore). It runs
    without the sandbox: the workspace-write sandbox keeps `.git` read-only, so git could not take its
    index lock. The hardened config and environment (no fsmonitor, no hooks, no attributes file, filter
    and diff drivers neutralised) apply in both modes, so a repository cannot name a program for git to run.
    """
    repo = Path(repo)
    env = environment(repo, timeout)
    command = list(argv)
    if sandbox_mod.available() and not write:
        top = _toplevel(repo, env, timeout) or repo
        try:
            command = sandbox_mod.wrap(command, top, "read-only")
        except ValueError:
            # The repository is / or holds the home directory: the sandbox
            # refuses it, and the hardened config above is what remains.
            command = list(argv)
    return _run(command, env, timeout)


def run_git(
    root: Path | str,
    *args: str,
    timeout: float = 60.0,
    check: bool = False,
    write: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run git in `root` through ``run()`` with the hardened options."""
    argv = ["git", *SAFE_OPTIONS, "-C", str(root), *args]
    done = run(argv, Path(root), timeout=timeout, write=write)
    if check and done.returncode != 0:
        raise subprocess.CalledProcessError(done.returncode, argv, done.stdout, done.stderr)
    return done
