"""Tests for running an offload provider in the review state (R3)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import offload
from faraday_ops.offload_config import OffloadError


def _init_git_ws(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / "hello.txt").write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.email=test@example.com", "-c", "user.name=test", "commit", "-qm", "init"],
        check=True,
    )
    return path


def _make_script(tmp_path: Path, name: str, body: str) -> str:
    script = tmp_path / name
    script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return str(script)


def _cfg(
    root: Path,
    cmd: list[str],
    *,
    review_cmd: list[str] | None = None,
    guard: str = "flags",
    read_only: bool = False,
) -> dict:
    entry: dict = {
        "name": "helper",
        "mode": "batch",
        "command": cmd,
        "read_only": read_only,
    }
    if review_cmd is not None:
        entry["review"] = {"command": review_cmd, "guard": guard}
    return {
        "offload": {
            "enabled": True,
            "cwd_roots": [str(root)],
            "chain": ["helper"],
            "providers": [entry],
        }
    }


def test_plan_review_state_uses_the_review_command(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, ["cli", "{prompt}", "--edit"], review_cmd=["cli", "{prompt}", "--review"])
    argv = offload.plan(cfg, "helper", "check this", cwd=str(tmp_path), state="review")
    assert argv[-1] == "--review"


def test_plan_without_state_uses_the_normal_command(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, ["cli", "{prompt}", "--edit"], review_cmd=["cli", "{prompt}", "--review"])
    argv = offload.plan(cfg, "helper", "check this", cwd=str(tmp_path))
    assert argv[-1] == "--edit"


def test_plan_review_state_on_a_read_only_provider_keeps_its_command(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, ["cli", "{prompt}", "--ro"], read_only=True)
    argv = offload.plan(cfg, "helper", "check this", cwd=str(tmp_path), state="review")
    assert argv[-1] == "--ro"


def test_plan_unknown_state_is_refused(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, ["cli", "{prompt}"], review_cmd=["cli", "{prompt}", "--review"])
    with pytest.raises(OffloadError, match="unknown state"):
        offload.plan(cfg, "helper", "check this", cwd=str(tmp_path), state="bogus")


def test_plan_review_state_without_a_review_block_is_refused(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, ["cli", "{prompt}"], read_only=False)
    with pytest.raises(OffloadError, match="no review state"):
        offload.plan(cfg, "helper", "check this", cwd=str(tmp_path), state="review")


def test_flags_guard_clean_review_returns_its_text(tmp_path: Path) -> None:
    ws = _init_git_ws(tmp_path / "ws")
    script = _make_script(tmp_path, "clean.sh", "echo 'looks clean'\n")
    cfg = _cfg(tmp_path, [script, "{prompt}", "--edit"], review_cmd=[script, "{prompt}", "--review"], guard="flags")
    result = offload.run(cfg, "helper", "review", cwd=str(ws), state="review")
    assert result["ok"] is True
    assert "looks clean" in result["stdout"]
    assert result["state"] == "review"
    assert result["guard"] == "flags"


def test_flags_guard_writer_fails_and_names_the_file(tmp_path: Path) -> None:
    ws = _init_git_ws(tmp_path / "ws")
    script = _make_script(tmp_path, "writer.sh", "echo 'looks fine'\necho oops > notes.txt\n")
    cfg = _cfg(tmp_path, [script, "{prompt}", "--edit"], review_cmd=[script, "{prompt}", "--review"], guard="flags")
    result = offload.run(cfg, "helper", "review", cwd=str(ws), state="review")
    assert result["ok"] is False
    assert "notes.txt" in str(result.get("error") or "")
    assert result["stdout"] == ""
    assert "notes.txt" in result.get("review_changed", [])
    assert result["state"] == "review"
    assert result["guard"] == "flags"


def test_copy_guard_writer_leaves_the_real_workspace_unchanged(tmp_path: Path) -> None:
    ws = _init_git_ws(tmp_path / "ws")
    before_files = {p.name: p.read_bytes() for p in ws.iterdir() if p.is_file()}
    script = _make_script(
        tmp_path,
        "copy_writer.sh",
        "echo 'reviewed'\necho changed > hello.txt\necho extra > notes.txt\n",
    )
    cfg = _cfg(tmp_path, [script, "{prompt}", "--edit"], review_cmd=[script, "{prompt}", "--review"], guard="copy")
    result = offload.run(cfg, "helper", "review", cwd=str(ws), state="review")
    after_files = {p.name: p.read_bytes() for p in ws.iterdir() if p.is_file()}
    assert result["ok"] is False
    assert result["stdout"] == ""
    assert "notes.txt" in str(result.get("error") or "") or "hello.txt" in str(result.get("error") or "")
    assert after_files == before_files
    assert result["state"] == "review"
    assert result["guard"] == "copy"


def test_copy_guard_removes_the_copy(tmp_path: Path) -> None:
    ws = _init_git_ws(tmp_path / "ws")
    marker = tmp_path / "ran_in.txt"
    script = _make_script(tmp_path, "record_cwd.sh", f"pwd > {marker}\necho 'ok'\n")
    cfg = _cfg(tmp_path, [script, "{prompt}"], review_cmd=[script, "{prompt}", "--review"], guard="copy")
    result = offload.run(cfg, "helper", "review", cwd=str(ws), state="review")
    assert result["ok"] is True
    ran_dir = Path(marker.read_text(encoding="utf-8").strip())
    assert ran_dir != ws.resolve()
    assert not ran_dir.exists()


def test_review_in_a_folder_that_is_not_a_git_tree_fails_closed(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.txt").write_text("hello\n", encoding="utf-8")
    script = _make_script(tmp_path, "clean2.sh", "echo 'ok'\n")
    cfg = _cfg(tmp_path, [script, "{prompt}"], review_cmd=[script, "{prompt}", "--review"], guard="flags")
    result = offload.run(cfg, "helper", "review", cwd=str(plain), state="review")
    assert result["ok"] is False
    assert "not a git work tree" in str(result.get("error") or "")
    assert result["stdout"] == ""


def test_run_without_state_is_unchanged(tmp_path: Path) -> None:
    ws = _init_git_ws(tmp_path / "ws")
    script = _make_script(tmp_path, "normal_writer.sh", "echo 'done'\necho built > out.txt\n")
    cfg = _cfg(tmp_path, [script, "{prompt}"], review_cmd=[script, "{prompt}", "--review"], guard="flags")
    result = offload.run(cfg, "helper", "build", cwd=str(ws))
    assert result["ok"] is True
    assert (ws / "out.txt").read_text(encoding="utf-8").strip() == "built"
