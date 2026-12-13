"""Regression tests for plan_gates base-copy isolation from editable finders."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import red_on_base


def _run(argv: list[str], cwd: Path) -> tuple[int, str]:
    result = subprocess.run(argv, capture_output=True, text=True, cwd=str(cwd), timeout=60, check=False)
    return (result.returncode, (result.stdout or "") + (result.stderr or ""))


def test_red_on_base_ignores_editable_finder_pointing_at_workspace(tmp_path: Path) -> None:
    """An editable finder pointing at the live workspace must not resolve new subpackages in base_tree."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_base.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    # Add a new subpackage in the live workspace only (not in base)
    (repo / "pkg" / "sub").mkdir()
    (repo / "pkg" / "sub" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "sub" / "mod.py").write_text("VALUE = 42\n", encoding="utf-8")
    (repo / "tests" / "test_sub.py").write_text(
        "from pkg.sub.mod import VALUE\n\n\ndef test_value():\n    assert VALUE == 42\n",
        encoding="utf-8",
    )

    # Simulate a setuptools editable finder on sys.meta_path via PYTHONPATH sitecustomize
    fake_site = tmp_path / "fake_site"
    fake_site.mkdir()
    (fake_site / "sitecustomize.py").write_text(
        "import sys\n"
        "from importlib.machinery import PathFinder\n"
        f"MAPPING = {{'pkg': {str(repo / 'pkg')!r}}}\n"
        "class _Finder:\n"
        "    @classmethod\n"
        "    def find_spec(cls, fullname, path=None, target=None):\n"
        "        parent, _, _ = fullname.rpartition('.')\n"
        "        if parent in MAPPING:\n"
        "            return PathFinder.find_spec(fullname, path=[MAPPING[parent]])\n"
        "        return None\n"
        "sys.meta_path.append(_Finder)\n",
        encoding="utf-8",
    )

    def run_with_editable(argv: list[str], cwd: Path) -> tuple[int, str]:
        import os
        env = {**os.environ, "PYTHONPATH": str(fake_site)}
        r = subprocess.run(argv, capture_output=True, text=True, cwd=str(cwd), env=env, timeout=60, check=False)
        return (r.returncode, (r.stdout or "") + (r.stderr or ""))

    res = red_on_base(
        repo,
        base,
        ["pkg/sub/__init__.py", "pkg/sub/mod.py", "tests/test_sub.py"],
        python=sys.executable,
        run=run_with_editable,
    )
    assert res.ok is True
    assert res.outcome == "weak-red", res


def test_base_pytest_argv_preserves_venv_site_packages_inside_workspace(tmp_path: Path) -> None:
    """A site-packages / venv path inside workspace must stay on sys.path so pytest and deps still import."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_base.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    # Create a virtualenv-like site-packages inside repo with a helper package and an editable finder
    venv_sp = repo / ".venv" / "lib" / "python3.12" / "site-packages"
    venv_sp.mkdir(parents=True)
    (venv_sp / "fake_dep.py").write_text("DEP_OK = 99\n", encoding="utf-8")
    (venv_sp / "sitecustomize.py").write_text(
        "import sys\n"
        "from importlib.machinery import PathFinder\n"
        f"MAPPING = {{'pkg': {str(repo / 'pkg')!r}}}\n"
        "class _Finder:\n"
        "    @classmethod\n"
        "    def find_spec(cls, fullname, path=None, target=None):\n"
        "        parent, _, _ = fullname.rpartition('.')\n"
        "        if parent in MAPPING:\n"
        "            return PathFinder.find_spec(fullname, path=[MAPPING[parent]])\n"
        "        return None\n"
        "sys.meta_path.append(_Finder)\n",
        encoding="utf-8",
    )

    (repo / "pkg" / "mod2.py").write_text("import fake_dep\nVAL = fake_dep.DEP_OK\n", encoding="utf-8")
    (repo / "tests" / "test_dep.py").write_text(
        "import fake_dep\nfrom pkg.mod2 import VAL\n\n\ndef test_dep():\n    assert fake_dep.DEP_OK == 99 and VAL == 99\n",
        encoding="utf-8",
    )

    def run_with_inside_venv(argv: list[str], cwd: Path) -> tuple[int, str]:
        import os
        env = {**os.environ, "PYTHONPATH": str(venv_sp)}
        r = subprocess.run(argv, capture_output=True, text=True, cwd=str(cwd), env=env, timeout=60, check=False)
        return (r.returncode, (r.stdout or "") + (r.stderr or ""))

    res = red_on_base(
        repo,
        base,
        ["pkg/mod2.py", "tests/test_dep.py"],
        python=sys.executable,
        run=run_with_inside_venv,
    )
    assert res.ok is True
    assert res.outcome == "weak-red", res

    # Also ensure missing pytest is never disguised as weak-red
    def run_missing_pytest(argv: list[str], cwd: Path) -> tuple[int, str]:
        return (1, "/usr/bin/python3: No module named pytest\n")

    res_missing = red_on_base(
        repo,
        base,
        ["pkg/mod2.py", "tests/test_dep.py"],
        python=sys.executable,
        run=run_missing_pytest,
    )
    assert res_missing.ok is False
    assert res_missing.outcome == "error"
