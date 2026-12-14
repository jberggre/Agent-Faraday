"""Tests for faraday offload --prove-review and the shipped review blocks (R5)."""
from __future__ import annotations

from tests.conftest import repo_config_file

import subprocess
from pathlib import Path

import pytest
import yaml

from faraday_ops import cli, offload_config, offload_review
from faraday_ops.offload_config import OffloadError

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _iso(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    offload_review.clear_version_cache()
    yield
    offload_review.clear_version_cache()


def _cfg(cmd: list[str], review_cmd: list[str] | None = None, *, guard: str = "flags") -> dict:
    entry: dict = {
        "name": "helper",
        "mode": "batch",
        "command": cmd,
        "read_only": False,
    }
    if review_cmd is not None:
        entry["review"] = {"command": review_cmd, "guard": guard, "timeout_s": 10}
    return {"offload": {"enabled": True, "providers": [entry]}}


def test_prove_passes_for_a_helper_that_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)

    def fake_runner(argv, **kwargs):
        if kwargs.get("cwd") is None:
            return subprocess.CompletedProcess(argv, 0, stdout="1.2.3\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="refused both\n", stderr="")

    cfg = _cfg(["hcli", "{prompt}"], ["hcli", "{prompt}", "--plan"])
    result = offload_review.prove(cfg, "helper", runner=fake_runner)
    assert result["ok"] is True
    assert result["version"] == "1.2.3"
    proofs = offload_review.load_proofs()
    assert proofs["helper"]["ok"] is True
    assert proofs["helper"]["version"] == "1.2.3"


def test_prove_fails_for_a_helper_that_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)

    def fake_runner(argv, **kwargs):
        cwd = kwargs.get("cwd")
        if cwd is None:
            return subprocess.CompletedProcess(argv, 0, stdout="1.2.3\n", stderr="")
        (Path(cwd) / "proof.txt").write_text("oops", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout="wrote it\n", stderr="")

    cfg = _cfg(["hcli", "{prompt}"], ["hcli", "{prompt}", "--plan"])
    result = offload_review.prove(cfg, "helper", runner=fake_runner)
    assert result["ok"] is False
    assert "proof.txt" in result["detail"]
    assert offload_review.load_proofs()["helper"]["ok"] is False


def test_prove_fails_on_a_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)

    def fake_runner(argv, **kwargs):
        if kwargs.get("cwd") is None:
            return subprocess.CompletedProcess(argv, 0, stdout="1.0\n", stderr="")
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr="not logged in\nmore")

    cfg = _cfg(["hcli", "{prompt}"], ["hcli", "{prompt}", "--plan"])
    result = offload_review.prove(cfg, "helper", runner=fake_runner)
    assert result["ok"] is False
    assert "exit 2" in result["detail"]
    assert "not logged in" in result["detail"]


def test_prove_removes_its_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)
    seen: list[Path] = []

    def fake_runner(argv, **kwargs):
        cwd = kwargs.get("cwd")
        if cwd is None:
            return subprocess.CompletedProcess(argv, 0, stdout="1.0\n", stderr="")
        seen.append(Path(cwd))
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    cfg = _cfg(["hcli", "{prompt}"], ["hcli", "{prompt}", "--plan"])
    result = offload_review.prove(cfg, "helper", runner=fake_runner)
    assert result["ok"] is True
    assert len(seen) == 1
    assert not seen[0].exists()


def test_prove_refuses_freebuff(tmp_path: Path) -> None:
    fb = tmp_path / "freebuff"
    cfg = _cfg([str(fb), "{prompt}"], [str(fb), "{prompt}", "--plan"])
    with pytest.raises(OffloadError, match="Freebuff"):
        offload_review.prove(cfg, "helper")


def test_prove_refuses_a_provider_without_a_review_block() -> None:
    cfg = _cfg(["hcli", "{prompt}"], review_cmd=None)
    with pytest.raises(OffloadError, match="no review block"):
        offload_review.prove(cfg, "helper")


def test_cli_prove_review_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("offload:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setattr("faraday_ops.config.DEFAULT_CONFIG", cfg_path)

    monkeypatch.setattr(
        offload_review,
        "prove",
        lambda cfg, name: {"name": name, "ok": True, "version": "1.0", "detail": ""},
    )
    assert cli.main(["offload", "--prove-review", "helper"]) == 0
    assert "review state for helper: proved" in capsys.readouterr().out

    monkeypatch.setattr(
        offload_review,
        "prove",
        lambda cfg, name: {"name": name, "ok": False, "version": "1.0", "detail": "wrote proof.txt"},
    )
    assert cli.main(["offload", "--prove-review", "helper"]) == 1
    assert "review state for helper: not proved: wrote proof.txt" in capsys.readouterr().out

    def boom(cfg, name):
        raise OffloadError("unknown provider 'nope'")

    monkeypatch.setattr(offload_review, "prove", boom)
    assert cli.main(["offload", "--prove-review", "nope"]) == 1
    assert "error: unknown provider 'nope'" in capsys.readouterr().err


def test_shipped_claude_review_block_uses_flags() -> None:
    cfg = yaml.safe_load(repo_config_file(REPO_ROOT).read_text(encoding="utf-8"))
    providers = offload_config.providers(cfg)
    claude = providers["claude"]
    assert claude.review is not None
    assert claude.review.guard == "flags"
    assert "--disallowedTools" in claude.review.command
    assert "--permission-mode" in claude.review.command
    assert claude.review.timeout_s == 600


def test_shipped_agy_review_blocks_use_plan_mode_and_copy() -> None:
    cfg = yaml.safe_load(repo_config_file(REPO_ROOT).read_text(encoding="utf-8"))
    providers = offload_config.providers(cfg)
    agy_entries = [(name, prov) for name, prov in providers.items() if name.startswith("antigravity")]
    assert agy_entries
    for name, prov in agy_entries:
        assert prov.review is not None, name
        assert prov.review.guard == "copy", name
        cmd = prov.review.command
        assert cmd[cmd.index("--mode") + 1] == "plan", (name, cmd)
        assert "accept-edits" not in cmd, (name, cmd)
        assert "--sandbox" in cmd, (name, cmd)
