"""FARADAY_NO_HELPER_PROBE=1 must stop every helper probe before it runs.

The defect (measured 2026-12-10): a full suite run started the real helper
programs on the machine, each with `--version`. The owner's rule is that Faraday
never launches Freebuff; a suite run outside the sandbox started it and left a
partial download and a Copilot package cache behind.

Every test here puts a stub helper on PATH: an executable in tmp_path/"bin" that
writes tmp_path/"ran" and prints "stub 1.0". Monkeypatch PATH so tmp_path/"bin"
comes first, so a probe that runs is recorded and a probe that is suppressed is
not.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import offload as offload_mod
from faraday_ops import router as router_mod

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def stub_on_path(tmp_path, monkeypatch):
    """Put an executable stub named 'opencode' on PATH; it writes tmp_path/'ran'."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "opencode"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, sys\n"
        f"pathlib.Path({str(tmp_path / 'ran')!r}).write_text('stub 1.0\\n')\n"
        "print('stub 1.0')\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return tmp_path


def _provider(name: str = "opencode", binary: str = "opencode"):
    """A minimal Provider whose binary is the stub on PATH."""
    return offload_mod.Provider(
        name=name,
        mode="batch",
        command=(binary, "--version"),
        probe_args=("--version",),
    )


def test_the_suite_turns_helper_probes_off():
    """conftest._isolated_faraday_env sets FARADAY_NO_HELPER_PROBE=1 for every test."""
    assert os.environ.get("FARADAY_NO_HELPER_PROBE") == "1"


def test_a_probe_starts_nothing_when_probes_are_off(stub_on_path, monkeypatch):
    """offload._probe returns None and router.probe reports ok=False without running."""
    monkeypatch.setenv("FARADAY_NO_HELPER_PROBE", "1")
    provider = _provider()

    # offload._probe must return None (no subprocess).
    assert offload_mod._probe(provider) is None
    assert not (stub_on_path / "ran").exists()

    # router.probe must return ok=False with the reason mentioning the env var.
    cfg = {"offload": {"providers": [{"name": "opencode", "mode": "batch",
                                       "command": ["opencode", "{prompt}"]}]}}
    report = router_mod.probe(cfg, "opencode")
    assert report["ok"] is False
    assert "FARADAY_NO_HELPER_PROBE" in report["reason"]
    assert not (stub_on_path / "ran").exists()


def test_a_probe_starts_the_helper_when_probes_are_on(stub_on_path, monkeypatch):
    """With the env var removed, the stub runs and writes tmp_path/'ran'."""
    monkeypatch.delenv("FARADAY_NO_HELPER_PROBE", raising=False)
    provider = _provider()

    version = offload_mod._probe(provider)
    assert version == "stub 1.0"
    assert (stub_on_path / "ran").exists()


def test_the_cli_doctor_starts_no_helper(stub_on_path, monkeypatch, tmp_path):
    """`python -m faraday_ops offload --doctor` must not start the stub."""
    monkeypatch.setenv("FARADAY_NO_HELPER_PROBE", "1")
    env = os.environ.copy()
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["HOME"] = str(tmp_path / "user")
    result = subprocess.run(
        [sys.executable, "-m", "faraday_ops", "offload", "--doctor"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "ran").exists()