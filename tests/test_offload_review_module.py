"""Tests for faraday_ops/offload_review.py: proofs, review-capable, copy guard."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from faraday_ops import offload_config
from faraday_ops import offload_review
from faraday_ops.offload_config import OffloadError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _cfg(providers_list):
    """Build a minimal cfg dict with the given provider specs."""
    return {"offload": {"providers": providers_list}}


def _fake_runner(stdout="1.0.0\n", returncode=0):
    """Return a callable that mimics subprocess.run and records calls."""
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=returncode, stdout=stdout, stderr="")

    runner.calls = calls
    return runner


@pytest.fixture(autouse=True)
def _clear_cache():
    """Every test starts with an empty version cache."""
    offload_review.clear_version_cache()
    yield
    offload_review.clear_version_cache()


# ---------------------------------------------------------------------------
# Proof round-trip
# ---------------------------------------------------------------------------

def test_save_and_load_proofs_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    entry = offload_review.save_proof("claude", version="1.2.3", ok=True, detail="all good")
    assert entry["version"] == "1.2.3"
    assert entry["ok"] is True
    assert entry["detail"] == "all good"
    assert "at" in entry

    proofs = offload_review.load_proofs()
    assert "claude" in proofs
    assert proofs["claude"]["version"] == "1.2.3"
    assert proofs["claude"]["ok"] is True

    # File exists on disk
    proof_file = tmp_path / "state" / offload_review.PROOFS_FILE
    assert proof_file.exists()
    data = json.loads(proof_file.read_text())
    assert data["claude"]["version"] == "1.2.3"


# ---------------------------------------------------------------------------
# Review-capable logic
# ---------------------------------------------------------------------------

def test_read_only_provider_is_review_capable_without_a_proof(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    cfg = _cfg([{"name": "ro", "command": ["ro", "{prompt}"], "read_only": True}])
    providers = offload_config.providers(cfg)
    p = providers["ro"]
    capable, reason = offload_review.review_capable(cfg, p)
    assert capable is True
    assert reason == "read-only provider"


def test_review_block_without_a_proof_is_not_capable(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "review": {"command": ["claude", "-p", "{prompt}"], "guard": "flags"},
    }])
    providers = offload_config.providers(cfg)
    p = providers["claude"]
    capable, reason = offload_review.review_capable(cfg, p)
    assert capable is False
    assert "no proved review state" in reason


def test_proof_for_the_current_version_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "review": {"command": ["claude", "-p", "{prompt}"], "guard": "flags"},
    }])
    providers = offload_config.providers(cfg)
    p = providers["claude"]

    runner = _fake_runner(stdout="2.0.0\n")
    offload_review.save_proof("claude", version="2.0.0", ok=True)
    capable, reason = offload_review.review_capable(cfg, p, version="2.0.0", runner=runner)
    assert capable is True
    assert "review state proved" in reason


def test_proof_for_an_older_version_does_not_count(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "review": {"command": ["claude", "-p", "{prompt}"], "guard": "flags"},
    }])
    providers = offload_config.providers(cfg)
    p = providers["claude"]

    runner = _fake_runner(stdout="3.0.0\n")
    offload_review.save_proof("claude", version="2.0.0", ok=True)
    capable, reason = offload_review.review_capable(cfg, p, version="3.0.0", runner=runner)
    assert capable is False
    assert "CLI changed" in reason


def test_failed_proof_does_not_count(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "review": {"command": ["claude", "-p", "{prompt}"], "guard": "flags"},
    }])
    providers = offload_config.providers(cfg)
    p = providers["claude"]

    runner = _fake_runner(stdout="1.0.0\n")
    offload_review.save_proof("claude", version="1.0.0", ok=False)
    capable, reason = offload_review.review_capable(cfg, p, version="1.0.0", runner=runner)
    assert capable is False
    assert "no proved review state" in reason


# ---------------------------------------------------------------------------
# Status lines
# ---------------------------------------------------------------------------

def test_status_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)

    # read-only
    cfg_ro = _cfg([{"name": "ro", "command": ["ro", "{prompt}"], "read_only": True}])
    p_ro = offload_config.providers(cfg_ro)["ro"]
    assert offload_review.status_line(cfg_ro, p_ro) == "reviews: read-only"

    # proved
    cfg_rev = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "review": {"command": ["claude", "-p", "{prompt}"], "guard": "flags"},
    }])
    p_rev = offload_config.providers(cfg_rev)["claude"]
    runner = _fake_runner(stdout="1.0.0\n")
    offload_review.save_proof("claude", version="1.0.0", ok=True)
    line = offload_review.status_line(cfg_rev, p_rev, version="1.0.0", runner=runner)
    assert line.startswith("reviews: proved ")

    # not proved (no proof at all)
    offload_review.clear_version_cache()
    # Remove the proof file to simulate no proof
    proof_file = tmp_path / "state" / offload_review.PROOFS_FILE
    if proof_file.exists():
        proof_file.unlink()
    line_np = offload_review.status_line(cfg_rev, p_rev, version="1.0.0", runner=runner)
    assert line_np == "reviews: not proved"

    # CLI changed
    offload_review.save_proof("claude", version="1.0.0", ok=True)
    line_changed = offload_review.status_line(cfg_rev, p_rev, version="2.0.0", runner=runner)
    assert line_changed == "reviews: CLI changed, prove again"


# ---------------------------------------------------------------------------
# review_provider
# ---------------------------------------------------------------------------

def test_review_provider_swaps_command_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "timeout_s": 300,
        "review": {
            "command": ["claude", "-p", "{prompt}", "--no-session"],
            "guard": "flags",
            "timeout_s": 600,
        },
    }])
    p = offload_config.providers(cfg)["claude"]
    rp = offload_review.review_provider(p)
    assert rp.command == ("claude", "-p", "{prompt}", "--no-session")
    assert rp.timeout_s == 600.0


def test_review_provider_without_a_block_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    cfg = _cfg([{"name": "plain", "command": ["plain", "{prompt}"]}])
    p = offload_config.providers(cfg)["plain"]
    with pytest.raises(OffloadError, match="has no review state"):
        offload_review.review_provider(p)


# ---------------------------------------------------------------------------
# copied_workspace
# ---------------------------------------------------------------------------

def test_copied_workspace_is_a_copy_and_is_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    src = tmp_path / "src"
    src.mkdir()
    (src / "file.txt").write_text("hello")
    (src / ".venv").mkdir()
    (src / ".venv" / "junk").write_text("skip me")
    (src / "node_modules").mkdir()
    (src / "node_modules" / "pkg").write_text("skip too")
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "cached.pyc").write_text("skip")
    (src / ".pytest_cache").mkdir()
    (src / ".pytest_cache" / "cache").write_text("skip")

    with offload_review.copied_workspace(src) as copy_path:
        assert copy_path.is_dir()
        assert (copy_path / "file.txt").read_text() == "hello"
        assert not (copy_path / ".venv").exists()
        assert not (copy_path / "node_modules").exists()
        assert not (copy_path / "__pycache__").exists()
        assert not (copy_path / ".pytest_cache").exists()
        copy_str = str(copy_path)

    # After the context manager exits, the copy is gone
    assert not Path(copy_str).exists()

    # Also test that it cleans up when the body raises
    with pytest.raises(ValueError):
        with offload_review.copied_workspace(src) as copy_path2:
            assert copy_path2.is_dir()
            copy_str2 = str(copy_path2)
            raise ValueError("boom")
    assert not Path(copy_str2).exists()


# ---------------------------------------------------------------------------
# cli_version caching
# ---------------------------------------------------------------------------

def test_cli_version_is_cached_per_argv(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "probe_args": ["--version"],
    }])
    p = offload_config.providers(cfg)["claude"]

    runner = _fake_runner(stdout="9.9.9\n")
    v1 = offload_review.cli_version(p, runner=runner)
    v2 = offload_review.cli_version(p, runner=runner)
    assert v1 == "9.9.9"
    assert v2 == "9.9.9"
    # The runner should have been called only once (cached)
    assert len(runner.calls) == 1


# ---------------------------------------------------------------------------
# FARADAY_NO_HELPER_PROBE suppresses probing
# ---------------------------------------------------------------------------

def test_no_probe_when_probes_are_off(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.setenv("FARADAY_NO_HELPER_PROBE", "1")
    cfg = _cfg([{
        "name": "claude",
        "command": ["claude", "{prompt}"],
        "review": {"command": ["claude", "-p", "{prompt}"], "guard": "flags"},
    }])
    p = offload_config.providers(cfg)["claude"]

    runner = _fake_runner(stdout="1.0.0\n")
    # cli_version returns "" without calling the runner
    v = offload_review.cli_version(p, runner=runner)
    assert v == ""
    assert len(runner.calls) == 0

    # A proved helper is not capable when probes are off (version is "")
    offload_review.save_proof("claude", version="1.0.0", ok=True)
    capable, reason = offload_review.review_capable(cfg, p, version="", runner=runner)
    assert capable is False
    assert "no proved review state" in reason