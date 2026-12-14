"""G4: Hard protected paths and read-only folder enforcement for file tools."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from faraday_ops import session as session_mod
from tests.conftest import repo_config_file
from faraday_ops.safety.protected_paths import protected_path_reason
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.tools_base import ToolContext, ToolError


def test_protected_path_reason_blocks_ssh_shell_rc_secrets_and_keyrings(tmp_path: Path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    blocked_cases = [
        fake_home / ".ssh" / "authorized_keys",
        fake_home / ".ssh" / "config",
        fake_home / ".gnupg" / "gpg.conf",
        fake_home / ".aws" / "credentials",
        fake_home / ".bashrc",
        fake_home / ".zshrc",
        fake_home / ".profile",
        fake_home / ".bash_profile",
        fake_home / ".zprofile",
        fake_home / ".zshenv",
        fake_home / ".config" / "fish" / "config.fish",
        fake_home / ".config" / "faraday" / "secrets.env",
        fake_home / ".local" / "share" / "keyrings" / "login.keyring",
    ]
    for target in blocked_cases:
        reason = protected_path_reason(target, home=fake_home)
        assert reason, f"expected {target} to be protected"

    normal = fake_home / "projects" / "app" / "main.py"
    assert protected_path_reason(normal, home=fake_home) == ""


def test_protected_path_reason_blocks_readonly_folders(tmp_path: Path):
    fake_home = tmp_path / "home"
    ro_dir = fake_home / "shared_docs"
    ro_dir.mkdir(parents=True)
    rw_dir = fake_home / "work"
    rw_dir.mkdir(parents=True)

    reason = protected_path_reason(ro_dir / "notes.md", home=fake_home, readonly_paths=[ro_dir])
    assert "read-only" in reason.lower()
    assert protected_path_reason(rw_dir / "notes.md", home=fake_home, readonly_paths=[ro_dir]) == ""


def test_tool_context_resolve_blocks_protected_and_readonly_writes_but_allows_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    (fake_home / ".ssh" / "config").write_text("Host *\n", encoding="utf-8")
    (fake_home / ".bashrc").write_text("# rc\n", encoding="utf-8")
    (fake_home / ".config" / "faraday").mkdir(parents=True)
    (fake_home / ".config" / "faraday" / "secrets.env").write_text("TOKEN=x\n", encoding="utf-8")
    ro_dir = fake_home / "reference"
    ro_dir.mkdir()
    (ro_dir / "spec.md").write_text("spec\n", encoding="utf-8")
    (fake_home / "editable.txt").write_text("ok\n", encoding="utf-8")

    monkeypatch.setenv("HOME", str(fake_home))
    sess = session_mod.Session()
    ctx = ToolContext(
        workspace=fake_home,
        session=sess,
        readonly_paths=(str(ro_dir),),
    )

    # Reads are still permitted on read-only folders
    assert ctx.resolve("reference/spec.md", must_exist=True, write=False) == (ro_dir / "spec.md").resolve()
    # Writes to normal files succeed
    assert ctx.resolve("editable.txt", write=True) == (fake_home / "editable.txt").resolve()

    # Writes to protected paths and read-only folders are refused
    for rel in (
        ".ssh/config",
        ".bashrc",
        ".config/faraday/secrets.env",
        "reference/spec.md",
    ):
        with pytest.raises(ToolError, match="protected|read-only"):
            ctx.resolve(rel, write=True)

    # Even with NO readonly_paths configured, hard-protected paths are STILL blocked!
    ctx_plain = ToolContext(workspace=fake_home, session=sess)
    with pytest.raises(ToolError, match="protected"):
        ctx_plain.resolve(".ssh/config", write=True)
    with pytest.raises(ToolError, match="protected"):
        ctx_plain.resolve(".bashrc", write=True)


def test_tool_context_respects_cfg_safety_readonly_paths(tmp_path: Path):
    ws = tmp_path / "ws"
    ro = ws / "docs_ro"
    ro.mkdir(parents=True)
    (ro / "readme.md").write_text("hi\n", encoding="utf-8")
    sess = session_mod.Session()
    ctx = ToolContext(
        workspace=ws,
        session=sess,
        cfg={"safety": {"readonly_paths": [str(ro)]}},
    )
    assert ctx.resolve("docs_ro/readme.md", must_exist=True, write=False) == (ro / "readme.md").resolve()
    with pytest.raises(ToolError, match="protected|read-only"):
        ctx.resolve("docs_ro/readme.md", write=True)


def test_run_request_accepts_plan_mode_and_readonly_paths(tmp_path: Path):
    req = RunRequest.from_body(
        {
            "prompt": "Inspect the docs",
            "workspace": str(tmp_path),
            "mode": "plan",
            "readonly_paths": [str(tmp_path / "docs")],
        }
    )
    assert req.mode == "plan"
    assert req.readonly_paths == (str(tmp_path / "docs"),)


def test_config_declares_safety_readonly_paths():
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert "readonly_paths" in cfg["safety"]
    assert isinstance(cfg["safety"]["readonly_paths"], list)
