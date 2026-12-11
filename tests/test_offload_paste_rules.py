"""The brief's rules reach the helpers that take the task on their command line.

Fourteen of the nineteen configured helpers take the task as `{prompt}` on argv;
they used to get the bare task with none of the rules. These tests pin the paste
path: rules after the task, no local folder names, the cap never pushed over,
and the recorded argv still showing `{prompt}`.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from faraday_ops import offload
from faraday_ops.offload_brief import brief_text, paste_text, rules_text

PY = sys.executable


def make_cfg(tmp_path: Path, **overrides) -> dict:
    node = {
        "enabled": True,
        "max_runs_per_day": 20,
        "cwd_roots": [str(tmp_path)],
        "providers": [
            {
                "name": "fake",
                "mode": "batch",
                "command": [PY, "-c", "import sys; print(sys.argv[1])", "{prompt}"],
                "timeout_s": 10,
            },
        ],
    }
    node.update(overrides)
    return {"offload": node}


def test_a_prompt_helper_gets_the_rules_after_the_task(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    result = offload.run(cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    stdout = str(result.get("stdout") or "")
    assert stdout.startswith("add one test")
    assert "Do not ask questions" in stdout
    assert "Do not commit, push" in stdout
    assert "BLOCKED: <one sentence" in stdout


def test_the_rules_name_no_local_folder(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    result = offload.run(cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert str(tmp_path) not in str(result.get("stdout") or "")


def test_an_echoed_prompt_is_not_read_as_blocked(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    result = offload.run(cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["blocked"] is False
    assert result["ok"] is True


def test_the_recorded_argv_hides_the_rules(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    result = offload.run(cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    argv = result["argv"]
    assert not any("Do not ask questions" in part for part in argv)
    assert argv[-1] == "{prompt}"


def test_the_rules_can_be_turned_off(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path, brief={"paste_rules": False})
    result = offload.run(cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert str(result.get("stdout") or "").strip() == "add one test"


def test_the_prompt_hash_is_of_the_task_alone(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    result = offload.run(cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["prompt_sha256"] == hashlib.sha256("add one test".encode("utf-8")).hexdigest()


def test_brief_and_paste_share_the_same_rules() -> None:
    bullets = [line for line in rules_text("X").splitlines() if line.strip()]
    pasted = paste_text("t")
    for line in bullets:
        assert line.replace("X", "the folder you were started in") in pasted
    assert rules_text("`/w`") in brief_text("t", workdir=Path("/w"))


def test_the_rules_are_left_out_when_they_would_pass_the_cap(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    cfg["offload"]["providers"][0]["max_prompt_chars"] = 200
    prompt = "y" * 150
    result = offload.run(cfg, "fake", prompt, cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["ok"] is True
    assert str(result.get("stdout") or "").strip() == prompt
    assert str(result.get("paste_rules") or "").startswith("left out")


def test_a_dry_run_is_unchanged(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    result = offload.run(
        cfg, "fake", "add one test", cwd=str(tmp_path), log_dir=tmp_path / "logs", dry_run=True
    )
    assert result["argv"][-1] == "add one test"