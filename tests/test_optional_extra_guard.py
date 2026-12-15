"""The app_wrapper extra is optional, and this is what keeps that true on a machine without it.

Two guards work together and neither one alone is enough. tests/conftest.py skips a module it
cannot import during directory recursion; a file named directly on the command line reaches
pytest before that hook, so the module itself also carries pytest.importorskip.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import textwrap
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_MODULE = "tests/test_web_common_images.py"


def _run_without_playwright(*args: str) -> subprocess.CompletedProcess[str]:
    """Run pytest in a child process whose playwright import is poisoned.

    A shim file that raises ImportError is not the same as an absent package: importorskip
    treats the two differently. The child sets playwright to None in sys.modules first, which
    is exactly what a `pip install` without the extra looks like.
    """
    child = textwrap.dedent(
        """
        import sys
        sys.modules["playwright"] = None
        import pytest
        raise SystemExit(pytest.main(sys.argv[1:]))
        """
    )
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONPATH"] = str(_ROOT)
    return subprocess.run(
        [sys.executable, "-c", child, "-q", "-p", "no:cacheprovider", *args],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
        check=False,
    )


def test_a_module_needing_the_extra_skips_instead_of_failing_collection() -> None:
    """The original CI failure was a collection error, which aborted every other test file."""
    result = _run_without_playwright(_MODULE)
    assert "ERROR collecting" not in result.stdout, result.stdout[-2000:]
    assert "skipped" in result.stdout


def test_the_guard_skips_that_module_before_pytest_reaches_it() -> None:
    result = _run_without_playwright("--collect-only", "tests")
    assert "ERROR collecting" not in result.stdout, result.stdout[-2000:]
    assert 'test_web_common_images' not in result.stdout


def test_a_module_that_imports_the_extra_at_call_time_is_still_skipped() -> None:
    """The dispatcher is imported inside a test in test_probe_images, not at the top of the file.

    A top-level importorskip covers that file on its own, so this asserts the guard's entry, not
    the file's own defence: drop the entry and the file fails one test and passes the other.
    """
    guard = (_ROOT / "tests" / "conftest_app_wrapper.py").read_text()
    assert "test_probe_images.py" in guard
    # The checkout has the extra, so read the table the guard builds rather than the answer.
    spec = importlib.util.spec_from_loader("guard_under_test", loader=None)
    module = importlib.util.module_from_spec(spec)
    exec(compile(guard, "conftest_app_wrapper.py", "exec"), module.__dict__)
    assert any("test_probe_images.py" in modules for _package, modules in module._NEEDS)
