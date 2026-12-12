"""Gate G6: doc-names — docs must not name things the code does not have."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gate_docs import doc_names
from faraday_ops.plan_gates import run_gates

_NOTIFY = 'TELEGRAM_CHAT_ENV = "FARADAY_TELEGRAM_CHAT_ID"\n'
_PARSERS = 'sub.add_parser("site", help="x")\n'


def _git(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _repo(tmp_path: Path) -> tuple[Path, str]:
    """A git repository under tmp_path with the base commit the gate checks against."""
    workspace = tmp_path / "repo"
    (workspace / "faraday_ops").mkdir(parents=True)
    (workspace / "docs").mkdir()
    (workspace / "faraday_ops" / "notify.py").write_text(_NOTIFY, encoding="utf-8")
    (workspace / "faraday_ops" / "cli_parsers.py").write_text(_PARSERS, encoding="utf-8")
    (workspace / "docs" / "OPERATIONS.md").write_text("# Ops\n", encoding="utf-8")
    _git(workspace, "init", "-q")
    _git(workspace, "add", ".")
    _git(workspace, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    base = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return workspace, base


def test_the_real_case_unknown_env_var_fails(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\nSet `FARADAY_CHAT_ID` and run `faraday site new x`.\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/OPERATIONS.md"])
    assert result.ok is False
    assert "FARADAY_CHAT_ID" in result.detail
    assert "docs/OPERATIONS.md" in result.detail


def test_known_env_var_passes(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\nSet `FARADAY_TELEGRAM_CHAT_ID`.\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/OPERATIONS.md"])
    assert result.ok is True


def test_unknown_command_fails(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\nRun `faraday nosuchcmd --help`.\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/OPERATIONS.md"])
    assert result.ok is False
    assert "nosuchcmd" in result.detail


def test_known_command_passes(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\nRun `faraday site new \"x\"`.\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/OPERATIONS.md"])
    assert result.ok is True


def test_planned_lines_are_skipped(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\n- [planned] `FARADAY_FUTURE_THING`\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/OPERATIONS.md"])
    assert result.ok is True


def test_only_added_lines_count(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    # The unknown name is already in the doc at the step's base; the step only adds an unrelated line.
    doc.write_text("# Ops\nSet `FARADAY_CHAT_ID`.\n", encoding="utf-8")
    _git(workspace, "add", ".")
    _git(workspace, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "older doc")
    step_base = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    doc.write_text("# Ops\nSet `FARADAY_CHAT_ID`.\nRestart the service afterwards.\n", encoding="utf-8")
    _git(workspace, "add", ".")
    _git(workspace, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "step")
    assert doc_names(workspace, step_base, ["docs/OPERATIONS.md"]).ok is True
    # Against the first base the same name is new, so it is flagged.
    assert doc_names(workspace, base, ["docs/OPERATIONS.md"]).ok is False


def test_new_untracked_doc_is_read_in_full(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "NEW.md"
    doc.write_text("# New\nSet `FARADAY_CHAT_ID`.\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/NEW.md"])
    assert result.ok is False
    assert "FARADAY_CHAT_ID" in result.detail


def test_no_doc_changes(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    result = doc_names(workspace, base, ["faraday_ops/notify.py"])
    assert result.ok is True
    assert result.detail == "no doc changes"


def test_run_gates_includes_doc_names(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\nSet `FARADAY_CHAT_ID`.\n", encoding="utf-8")

    def _run(argv, cwd, timeout=1800):
        return (0, "")

    results = run_gates(workspace, base, "", python=sys.executable, run=_run, workers=0)
    names = [r.name for r in results]
    assert "doc-names" in names
    doc_names_result = next(r for r in results if r.name == "doc-names")
    assert doc_names_result.ok is False
    assert "FARADAY_CHAT_ID" in doc_names_result.detail

def test_a_command_registered_across_lines_is_known(tmp_path: Path):
    workspace, base = _repo(tmp_path)
    (workspace / "faraday_ops" / "cli_more.py").write_text(
        'def add(sub):\n    sub.add_parser(\n        "harbor", help="boats"\n    )\n', encoding="utf-8"
    )
    doc = workspace / "docs" / "OPERATIONS.md"
    doc.write_text("# Ops\nRun `faraday harbor list`.\n", encoding="utf-8")
    result = doc_names(workspace, base, ["docs/OPERATIONS.md", "faraday_ops/cli_more.py"])
    assert result.ok is True, result.detail
