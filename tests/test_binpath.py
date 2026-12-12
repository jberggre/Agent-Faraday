"""Helper CLIs installed in the owner's own bin folders are found from a service.

A systemd user service, a desktop launcher and cron all start Faraday with a
short PATH that leaves out ~/.local/bin. Claude Code's native installer and the
Antigravity installer both put their launcher there, so the App said Claude and
Antigravity were not installed (and, being optional, hid them) on a machine
where both run fine from a terminal.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from faraday_ops import binpath


def _exe(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target


def test_local_bin_is_offered_when_it_exists(tmp_path):
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    dirs = binpath.user_bin_dirs(home=tmp_path, environ={}, platform="linux")
    assert str(tmp_path / ".local" / "bin") in dirs


def test_missing_folders_are_not_offered(tmp_path):
    dirs = binpath.user_bin_dirs(home=tmp_path, environ={}, platform="linux")
    assert all(os.path.isdir(entry) for entry in dirs)
    assert str(tmp_path / ".local" / "bin") not in dirs


def test_npm_prefix_from_env_and_npmrc(tmp_path):
    from_env = tmp_path / "npm-env"
    (from_env / "bin").mkdir(parents=True)
    from_rc = tmp_path / ".npm-global"
    (from_rc / "bin").mkdir(parents=True)
    (tmp_path / ".npmrc").write_text(f"color=false\nprefix = {from_rc}\n", encoding="utf-8")

    dirs = binpath.user_bin_dirs(
        home=tmp_path, environ={"NPM_CONFIG_PREFIX": str(from_env)}, platform="linux"
    )

    assert str(from_env / "bin") in dirs
    assert str(from_rc / "bin") in dirs


def test_npmrc_prefix_with_tilde(tmp_path):
    (tmp_path / "npm-tools" / "bin").mkdir(parents=True)
    (tmp_path / ".npmrc").write_text("prefix=~/npm-tools\n", encoding="utf-8")
    dirs = binpath.user_bin_dirs(home=tmp_path, environ={}, platform="linux")
    assert str(tmp_path / "npm-tools" / "bin") in dirs


def test_nvm_newest_node_first(tmp_path):
    versions = tmp_path / ".nvm" / "versions" / "node"
    for name in ("v9.11.2", "v22.3.0", "v20.11.1"):
        (versions / name / "bin").mkdir(parents=True)
    dirs = binpath.user_bin_dirs(home=tmp_path, environ={}, platform="linux")
    nvm = [entry for entry in dirs if ".nvm" in entry]
    assert nvm == [str(versions / name / "bin") for name in ("v22.3.0", "v20.11.1", "v9.11.2")]


def test_extend_path_appends_without_reordering(tmp_path):
    _exe(tmp_path / ".local" / "bin", "claude")
    environ = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}

    added = binpath.extend_path(environ, home=tmp_path, platform="linux", system=())

    assert added == [str(tmp_path / ".local" / "bin")]
    assert environ["PATH"] == f"/usr/bin:/bin:{tmp_path / '.local' / 'bin'}"


def test_extend_path_is_idempotent_and_skips_present_dirs(tmp_path):
    local = tmp_path / ".local" / "bin"
    local.mkdir(parents=True)
    environ = {"PATH": f"{local}:/usr/bin"}

    assert binpath.extend_path(environ, home=tmp_path, platform="linux", system=()) == []
    assert environ["PATH"] == f"{local}:/usr/bin"
    assert binpath.extend_path(environ, home=tmp_path, platform="linux", system=()) == []


def test_extend_path_works_with_no_path_at_all(tmp_path):
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    environ: dict[str, str] = {}
    binpath.extend_path(environ, home=tmp_path, platform="linux", system=())
    assert environ["PATH"] == str(tmp_path / ".local" / "bin")


def test_owner_can_opt_out(tmp_path):
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    environ = {"PATH": "/usr/bin", binpath.KEEP_PATH_ENV: "1"}
    assert binpath.extend_path(environ, home=tmp_path, platform="linux", system=()) == []
    assert environ["PATH"] == "/usr/bin"


def _cfg_with_claude_and_agy() -> dict:
    return {
        "offload": {
            "providers": [
                {"name": "claude", "command": ["claude", "-p", "{prompt}"], "optional": True},
                {"name": "antigravity", "command": ["agy", "-p", "{prompt}"], "optional": True},
            ]
        }
    }


@pytest.mark.skipif(os.name == "nt", reason="POSIX service PATH")
def test_helpers_in_local_bin_show_as_installed_after_entry(tmp_path, monkeypatch):
    """The owner's report: Claude Code and Agy installed, but not shown."""
    from faraday_ops import offload

    local = tmp_path / ".local" / "bin"
    _exe(local, "claude")
    _exe(local, "agy")
    monkeypatch.setenv("HOME", str(tmp_path))
    # What a systemd user manager hands a service.
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin:/bin")
    monkeypatch.delenv(binpath.KEEP_PATH_ENV, raising=False)
    cfg = _cfg_with_claude_and_agy()

    before = {row["name"]: row["installed"] for row in offload.helper_states(cfg)}
    assert before == {"claude": False, "antigravity": False}

    binpath.extend_path()

    after = {row["name"]: row for row in offload.helper_states(cfg)}
    assert after["claude"]["installed"] is True
    assert after["antigravity"]["installed"] is True
    assert after["claude"]["state"] != "not_installed"
    # A run's child gets the same PATH, so `claude` starts, not only shows.
    child = offload.child_env(cfg, offload.providers(cfg)["claude"])
    assert str(local) in child["PATH"].split(os.pathsep)


def test_entry_extends_path_before_the_cli_runs(tmp_path, monkeypatch):
    from faraday_ops import entry

    (tmp_path / ".local" / "bin").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv(binpath.KEEP_PATH_ENV, raising=False)
    monkeypatch.setenv(entry.SECRETS_FILE_ENV, str(tmp_path / "no-secrets.env"))
    seen: dict[str, str] = {}

    def fake_cli(args):
        seen["PATH"] = os.environ["PATH"]
        return 0

    monkeypatch.setattr(entry, "cli_main", fake_cli)
    assert entry.main(["--version"]) == 0
    assert str(tmp_path / ".local" / "bin") in seen["PATH"].split(os.pathsep)


def test_shared_folders_are_offered_after_user_folders(tmp_path):
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    shared = tmp_path / "shared-bin"
    shared.mkdir()
    dirs = binpath.user_bin_dirs(
        home=tmp_path, environ={}, platform="linux", system=[str(shared), "/no/such/dir"]
    )
    assert dirs == [str(tmp_path / ".local" / "bin"), str(shared)]


def test_windows_npm_folder_and_prefix_without_bin(tmp_path):
    appdata = tmp_path / "AppData" / "Roaming"
    (appdata / "npm").mkdir(parents=True)
    prefix = tmp_path / "npm-prefix"
    prefix.mkdir()
    dirs = binpath.user_bin_dirs(
        home=tmp_path,
        environ={"APPDATA": str(appdata), "NPM_CONFIG_PREFIX": str(prefix)},
        platform="win32",
    )
    assert str(appdata / "npm") in dirs
    assert str(prefix) in dirs


def test_a_system_binary_keeps_precedence(tmp_path):
    system = tmp_path / "usr-bin"
    _exe(system, "claude")
    _exe(tmp_path / ".local" / "bin", "claude")
    environ = {"PATH": str(system)}
    binpath.extend_path(environ, home=tmp_path, platform="linux", system=())
    import shutil

    assert shutil.which("claude", path=environ["PATH"]) == str(system / "claude")
