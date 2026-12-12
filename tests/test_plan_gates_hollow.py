"""Tests for faraday_ops.plan_gates_hollow — the gate that refuses placeholder code and tests that cannot fail."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import run_gates
from faraday_ops.plan_gates_hollow import hollow_gate
from tests.test_plan_gates import _run


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _init_repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    """Create a git repo with the given files, commit them, return (repo, base)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _changed(repo: Path, base: str) -> list[str]:
    return _git(repo, "diff", "--name-only", base).splitlines()


# Placeholder text in added product lines


def test_placeholder_comment_in_new_code_fails(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    (repo / "pkg" / "mod.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    # For now, return None\n    return None\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["pkg/mod.py"]
    result = hollow_gate(repo, base, changed)
    assert result.name == "hollow"
    assert result.ok is False
    assert result.outcome == "hollow"
    assert "pkg/mod.py" in result.detail


def test_placeholder_already_in_base_is_not_judged(tmp_path: Path):
    repo, base = _init_repo(
        tmp_path,
        {"pkg/__init__.py": "", "pkg/mod.py": "# For now, this is a placeholder\n\ndef add(a, b):\n    return a + b\n"},
    )
    # The step changes another line of the same file; the placeholder line is untouched.
    (repo / "pkg" / "mod.py").write_text(
        "# For now, this is a placeholder\n\ndef add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["pkg/mod.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is True
    assert result.outcome == "clean"


# pass-only bodies


def test_pass_only_method_fails(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": ""})
    (repo / "pkg" / "mod.py").write_text(
        "class Thing:\n    def do_it(self):\n        pass\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["pkg/mod.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is False
    assert result.outcome == "hollow"
    assert "pkg/mod.py" in result.detail


def test_protocol_and_abstract_stubs_pass(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": ""})
    (repo / "pkg" / "mod.py").write_text(
        "from abc import ABC, abstractmethod\nfrom typing import Protocol\n\n\n"
        "class Proto(Protocol):\n    def method(self) -> None: ...\n\n\n"
        "class Base(ABC):\n    @abstractmethod\n    def method(self) -> None: ...\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["pkg/mod.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is True
    assert result.outcome == "clean"


# Vacuous test asserts


def test_vacuous_bool_assert_fails(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"tests/__init__.py": "", "tests/test_x.py": ""})
    (repo / "tests" / "test_x.py").write_text(
        "def test_x():\n    r = None\n    assert r is None or r is True or r is False\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["tests/test_x.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is False
    assert result.outcome == "hollow"
    assert "tests/test_x.py" in result.detail


def test_hasattr_only_test_fails(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"tests/__init__.py": "", "tests/test_x.py": ""})
    (repo / "tests" / "test_x.py").write_text(
        "def test_x():\n    assert hasattr([], 'append')\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["tests/test_x.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is False
    assert result.outcome == "hollow"


def test_test_without_asserts_fails(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"tests/__init__.py": "", "tests/test_x.py": ""})
    (repo / "tests" / "test_x.py").write_text(
        "def test_x():\n    x = 1\n    y = 2\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["tests/test_x.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is False
    assert result.outcome == "hollow"


def test_pytest_raises_counts_as_an_assert(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"tests/__init__.py": "", "tests/test_x.py": ""})
    (repo / "tests" / "test_x.py").write_text(
        "import pytest\n\n\ndef test_x():\n    with pytest.raises(ValueError):\n        raise ValueError('boom')\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["tests/test_x.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is True
    assert result.outcome == "clean"


def test_real_assert_passes(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"tests/__init__.py": "", "tests/test_x.py": ""})
    (repo / "tests" / "test_x.py").write_text(
        "def test_x():\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    changed = _changed(repo, base) + ["tests/test_x.py"]
    result = hollow_gate(repo, base, changed)
    assert result.ok is True
    assert result.outcome == "clean"


# Wiring


def test_run_gates_includes_the_hollow_gate(tmp_path: Path):
    repo, base = _init_repo(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    (repo / "pkg" / "mod.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    # For now, return None\n    return None\n",
        encoding="utf-8",
    )
    results = run_gates(repo, base, "", python=sys.executable, run=_run, workers=0)
    hollow = [r for r in results if r.name == "hollow"]
    assert len(hollow) == 1
    assert hollow[0].ok is False
    assert hollow[0].outcome == "hollow"
