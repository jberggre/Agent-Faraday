"""The CI workflow must prove the README's Quick start works on a clean machine.

These tests read repository files only (no writes), so they are hermetic and
pass twice in a row.
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _run_text(job: dict) -> str:
    """The joined `run` text of every step in *job*."""
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_the_fresh_install_job_exists() -> None:
    doc = _workflow()
    jobs = doc["jobs"]
    assert "fresh-install" in jobs, "the workflow has no fresh-install job"
    job = jobs["fresh-install"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert "timeout-minutes" in job


def test_it_installs_with_bootstrap_only() -> None:
    doc = _workflow()
    job = doc["jobs"]["fresh-install"]
    text = _run_text(job)
    assert "./bootstrap.sh" in text
    assert "requirements-dev" not in text
    assert "setup-python" not in text
    for step in job["steps"]:
        assert step.get("uses") != "actions/setup-python"


def test_it_runs_the_first_commands() -> None:
    doc = _workflow()
    job = doc["jobs"]["fresh-install"]
    text = _run_text(job)
    bootstrap_idx = text.index("./bootstrap.sh")
    help_idx = text.index("faraday --help")
    doctor_idx = text.index("faraday doctor")
    suggest_idx = text.index("faraday models suggest")
    assert bootstrap_idx < help_idx < doctor_idx < suggest_idx


def test_the_existing_gate_is_unchanged() -> None:
    doc = _workflow()
    jobs = doc["jobs"]
    assert "verification-gate" in jobs
    gate = jobs["verification-gate"]
    assert gate["runs-on"] == "ubuntu-latest"
    versions = gate["strategy"]["matrix"]["python-version"]
    assert versions == ["3.12", "3.13"]


def test_the_workflow_still_runs_on_push_to_main() -> None:
    doc = _workflow()
    # In PyYAML the `on` key loads as True.
    on = doc.get("on", doc.get(True))
    assert "main" in on["push"]["branches"]


def test_the_macos_fresh_install_job_covers_both_chips() -> None:
    doc = _workflow()
    jobs = doc["jobs"]
    assert "fresh-install-macos" in jobs, "the workflow has no fresh-install-macos job"
    job = jobs["fresh-install-macos"]
    assert job["strategy"]["matrix"]["os"] == ["macos-15-intel", "macos-15"]
    assert job["strategy"]["fail-fast"] is False
    assert job["runs-on"] == "${{ matrix.os }}"
    assert "timeout-minutes" in job


def test_macos_install_uses_the_system_bash() -> None:
    doc = _workflow()
    job = doc["jobs"]["fresh-install-macos"]
    text = _run_text(job)
    assert "/bin/bash ./bootstrap.sh" in text
    for step in job["steps"]:
        assert step.get("uses") != "actions/setup-python"


def test_macos_install_runs_the_first_commands() -> None:
    doc = _workflow()
    job = doc["jobs"]["fresh-install-macos"]
    text = _run_text(job)
    bootstrap_idx = text.index("./bootstrap.sh")
    help_idx = text.index("faraday --help")
    doctor_idx = text.index("faraday doctor")
    suggest_idx = text.index("faraday models suggest")
    assert bootstrap_idx < help_idx < doctor_idx < suggest_idx