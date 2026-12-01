"""Run a project's own checks, in the sandbox, on what is committed: a failure is something to fix."""
from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..workbench import sandbox
from . import trial as trial_mod

MAX_TAIL = 4000

# Tests, and the files that say which tests run. fnmatch's * crosses folders.
JUDGES = (
    "tests/*", "*/tests/*", "test/*", "*/test/*", "__tests__/*", "*/__tests__/*", "test_*.py", "*/test_*.py",
    "*_test.py", "*.test.?s", "*.test.??s", "*.spec.?s", "*.spec.??s", "conftest.py", "*/conftest.py",
    "pytest.ini", "*/pytest.ini", "tox.ini", "*/tox.ini", "setup.cfg", "*/setup.cfg", "pyproject.toml",
    "*/pyproject.toml", "package.json", "*/package.json", "makefile", "*/makefile",
    "gnumakefile", "*/gnumakefile", ".pytest.ini", "*/.pytest.ini", "pytest.toml", "*/pytest.toml", ".pytest.toml",
    "*/.pytest.toml", "noxfile.py", "*/noxfile.py", ".coveragerc", "*/.coveragerc",
)


def frozen(argvs: Sequence[Sequence[str]]) -> tuple[str, ...]:
    """Patterns a fix may not touch: what decides whether it worked."""
    named = (token for argv in argvs for token in list(argv)[1:] if "/" in token or "." in token)
    return (*JUDGES, *sorted({token.removeprefix("./") for token in named if not re.search(r"[\s*?\[]", token)}))


def judges(path: str, argvs: Sequence[Sequence[str]]) -> bool:
    return any(fnmatch.fnmatchcase(path.casefold(), pattern.casefold()) for pattern in frozen(argvs))


def commands(root: Path) -> list[list[str]]:
    """The commands a plan may use here, as a menu. The sandbox has no project virtualenv, so ours is used."""
    menu: list[list[str]] = []
    tests = sorted(p for p in (root / "tests").glob("test_*.py")) if (root / "tests").is_dir() else []
    if tests:
        menu.append([sys.executable, "-m", "pytest", "-q"])
        menu += [[sys.executable, "-m", "pytest", "-q", f"tests/{p.name}"] for p in tests[:20]]
    if (root / "check.py").is_file():
        menu.append([sys.executable, "check.py"])
    return menu


def run(project: Path, argv: list[str], *, timeout_s: float = 300.0) -> dict[str, Any]:
    """Exit code and bounded output of one command on a fresh copy of HEAD."""
    if not sandbox.available():
        return {"ok": False, "reason": "bubblewrap sandbox is unavailable"}
    deadline = time.monotonic() + timeout_s
    with tempfile.TemporaryDirectory(prefix="faraday-checks-") as folder:
        root = Path(folder)
        env = trial_mod._git_env(root)
        try:
            base = trial_mod._git_checked(project, ["rev-parse", "HEAD"], env=env, deadline=deadline).strip()
            filters = trial_mod._configured_filters(project, base, env, deadline)
            tree = trial_mod._export_base(project, root, base, env, deadline, filters)
            done = trial_mod._execute(
                argv, trial_mod._fresh(tree, root / "work"), trial_mod._environment(),
                deadline=deadline, cancel=None, runner=None,
            )
        except (OSError, ValueError, trial_mod._Stopped, subprocess.SubprocessError) as exc:
            return {"ok": False, "reason": str(getattr(exc, "reason", exc))[:200] or "could not run"}
        finally:
            for part in ("base", "work"):
                trial_mod._remove(root / part)
    tail = trial_mod._clean_tail(done.stdout + done.stderr)
    return {
        "ok": True, "exit": done.code, "timed_out": done.timed_out, "tail": tail[-MAX_TAIL:],
        "failing": sorted(set(trial_mod.FAILED_IDS.findall(done.stdout)))[:20], "base": base,
    }


def opportunity(project: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """(something to fix, or None; a problem to report, or nothing)."""
    root = Path(project["path"])
    menu = commands(root)
    if not menu:
        return None, ""
    said = run(root, menu[0])
    if not said["ok"]:
        return None, said["reason"]
    # 5 is pytest's "there are no tests", 126 and 127 are "could not start".
    if said["exit"] in (0, 5, 126, 127) or said["timed_out"]:
        return None, "its checks could not be run" if said["exit"] in (126, 127) or said["timed_out"] else ""
    count = len(said["failing"]) or 1
    return {
        "project": str(root), "kind": "failing_check", "cause": "failing_check",
        "title": f"{count} check{'s' if count > 1 else ''} failing on what is committed",
        "evidence": {"source": "checks", "count": count, "ids": said["failing"], "reasons": ["failing_check"]},
        "score": 6.0, "weight": project.get("weight", 1.0), "local_only": bool(project.get("private")),
    }, ""
