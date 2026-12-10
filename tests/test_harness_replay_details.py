"""Tests for the Details section of the harness replay report."""
from __future__ import annotations

from pathlib import Path

import yaml

from tests.test_harness_replay import (
    _git,
    _repo,
    _step,
    harness_replay,
)


def test_the_report_lists_a_failed_gates_detail(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    _step(repo, {"pkg/mod.py": "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "fail-case", "repo": str(repo), "base": base, "commit": step_commit, "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    work.mkdir()

    def fake_gates(clone: Path, base_sha: str, task: str, *, python: str, cache_dir: Path | None) -> list:
        from faraday_ops.plan_gates import GateResult
        return [GateResult(name="regressions", ok=False, outcome="regressions", detail="regressions 1: tests/test_x.py::test_y")]

    harness_replay.main(["--cases", str(cases_file), "--work", str(work)], gates=fake_gates)

    report_text = (work / "REPLAY.md").read_text(encoding="utf-8")
    assert "## Details" in report_text
    assert "fail-case / regressions: regressions 1: tests/test_x.py::test_y" in report_text


def test_a_long_detail_is_cut_to_one_line(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    _step(repo, {"pkg/mod.py": "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "long-detail", "repo": str(repo), "base": base, "commit": step_commit, "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    work.mkdir()

    long_detail = "x" * 500 + "\n" + "y" * 100

    def fake_gates(clone: Path, base_sha: str, task: str, *, python: str, cache_dir: Path | None) -> list:
        from faraday_ops.plan_gates import GateResult
        return [GateResult(name="regressions", ok=False, outcome="regressions", detail=long_detail)]

    harness_replay.main(["--cases", str(cases_file), "--work", str(work)], gates=fake_gates)

    report_text = (work / "REPLAY.md").read_text(encoding="utf-8")
    assert "## Details" in report_text

    # Find the detail line
    lines = report_text.splitlines()
    detail_lines = [line for line in lines if "long-detail / regressions:" in line]
    assert len(detail_lines) == 1
    detail_line = detail_lines[0]

    # The detail should be on one line and no longer than 300 chars plus "..."
    # Extract the detail part after "- long-detail / regressions: "
    prefix = "- long-detail / regressions: "
    assert detail_line.startswith(prefix)
    detail_part = detail_line[len(prefix):]
    assert len(detail_part) <= 303  # 300 chars + "..."


def test_a_clean_run_says_none(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    _step(repo, {"pkg/mod.py": "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "clean-case", "repo": str(repo), "base": base, "commit": step_commit, "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    work.mkdir()

    def fake_gates(clone: Path, base_sha: str, task: str, *, python: str, cache_dir: Path | None) -> list:
        return []

    harness_replay.main(["--cases", str(cases_file), "--work", str(work)], gates=fake_gates)

    report_text = (work / "REPLAY.md").read_text(encoding="utf-8")
    assert "## Details" in report_text
    assert "- none" in report_text