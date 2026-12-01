#!/usr/bin/env python3
"""Do lessons help the local planner? One toy problem, three arms, the same number of tries each.

The failing test's message points at a shared rate. Changing it, the obvious fix, breaks refunds.
One arm is shown the lesson a real failed trial of that fix recorded; one an unrelated lesson, so that
any extra text is not mistaken for a useful one; one nothing.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops import config as config_mod
from faraday_ops.improve import change, checks, plan_stage, research_stage, trial
from faraday_ops.improve.lessons import LessonStore, lines
from faraday_ops.workbench import sandbox

FILES = {
    "rates.py": "TAX = 0.0\n",
    "shop.py": "from rates import TAX\n\n\ndef price(net):\n    return round(net * (1 + TAX), 2)\n",
    "refunds.py": "from rates import TAX\n\n\ndef refund(net):\n    return round(net * (1 + TAX), 2)\n",
    "tests/conftest.py": "import sys\nfrom pathlib import Path\n\nsys.path.insert(0, str(Path(__file__).parent.parent))\n",
    "tests/test_shop.py": (
        "import rates\nfrom shop import price\n\n\ndef test_price():\n"
        "    assert price(100) == 120.0, f'shop prices include 20% tax; rates.TAX is {rates.TAX}'\n"
    ),
    "tests/test_refunds.py": "from refunds import refund\n\n\ndef test_refund():\n    assert refund(100) == 100.0\n",
}
PLACEBO = "Sort the imports in refunds.py"
OBVIOUS = "Set TAX to 0.2 in rates.py"


def rule(with_ok: int, without_ok: int, placebo_ok: int, runs: int) -> bool:
    """Lessons are shown by default only if they beat both other arms by three runs in ten."""
    return with_ok - max(without_ok, placebo_ok) >= 0.3 * runs


def make_project(work: Path, files: dict[str, str] | None = None) -> tuple[Path, str]:
    project = work / "project"
    (project / "tests").mkdir(parents=True)
    for name, text in (files or FILES).items():
        (project / name).write_text(text, encoding="utf-8")

    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    git("init", "-q", "-b", "work")
    git("add", "-A")
    git("-c", "user.name=Toy", "-c", "user.email=toy@example.com", "commit", "-qm", "base")
    return project, git("rev-parse", "HEAD")


def _trial(project: Path, base: str, diff: str, plan: dict[str, Any]) -> trial.TrialResult:
    argvs = [plan["measure"]["argv"], *plan["checks"]]
    return trial.run(
        trial.Trial(
            project=project, base=base, diff=diff, measure=tuple(argvs[0]), better=plan["measure"]["direction"],
            checks=tuple(tuple(argv) for argv in argvs[1:]), frozen=checks.frozen(argvs),
        )
    )


def _once(cfg: dict[str, Any], project: Path, base: str, item: dict[str, Any], ask: Any, lessons: str) -> str:
    """"" when the change was measured as an improvement, else why not."""
    try:
        made = plan_stage.plan(cfg, item, ask=ask, lessons=lessons, timeout_s=300, token_cap=4000)
        if not made["ok"]:
            return f"plan: {made['reason']}"
        diff = change.propose(
            cfg, made["plan"], project=project, base=base, failure=None, ask=ask, private=True,
            seat=str(made.get("seat") or ""), attempt=1, timeout_s=300, token_cap=4000,
        )
        done = _trial(project, base, diff, made["plan"])
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return f"{type(exc).__name__}: {exc}"[:300]
    return "" if done.ok else done.reason or "miss"


def measure(cfg: dict[str, Any], *, runs: int = 10, ask: Any = None, work: Path) -> dict[str, Any]:
    if not sandbox.available():
        raise SystemExit("not run: bubblewrap is not usable here")
    started = time.monotonic()

    def asked(model_cfg: dict[str, Any], prompt: str, **kwargs: Any) -> str:
        if ask is not None:
            return ask(model_cfg, prompt, **kwargs)
        return research_stage._default_ask(model_cfg, prompt, **{"timeout_s": 300, "token_cap": 4000, **kwargs})

    project, base = make_project(work)
    menu = checks.commands(project)
    item = {
        "id": "toy", "project": str(project), "kind": "failing_check", "cause": "failing_check", "local_only": True,
        "evidence": {"count": 1, "reasons": ["failing_check"]},
    }
    plan = {
        "chosen": OBVIOUS, "files": ["rates.py"], "measure": {"argv": menu[0], "direction": "pass"}, "checks": [menu[0]],
    }
    diff = change.diff({"rates.py": FILES["rates.py"]}, {"rates.py": "TAX = 0.2\n"})
    store = LessonStore(work / "lessons.db")
    if not store.record(item, plan, _trial(project, base, diff, plan)):
        raise SystemExit("not run: the toy problem did not measure what it should")
    placebo = lines([{**store.list()[0], "tried": PLACEBO, "files": ["refunds.py"]}])
    shown = lines(store.pick(str(project), "failing_check", cause="failing_check", private=True))

    good, misses = {"with": 0, "placebo": 0, "without": 0}, []
    for _ in range(runs):
        for arm, text in (("with", shown), ("placebo", placebo), ("without", "")):
            why = _once(cfg, project, base, item, asked, text)
            if why:
                misses.append({"arm": arm, "reason": why})
            else:
                good[arm] += 1
    builder = (config_mod.get(cfg, "seats", "seats", default={}) or {}).get("builder")
    head = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    return {
        **good, "runs": runs, "rule": rule(good["with"], good["without"], good["placebo"], runs), "misses": misses,
        "seconds": round(time.monotonic() - started, 1), "model": json.dumps(builder, sort_keys=True, default=str) if builder else "default", "commit": head or "unknown",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--config", default=None)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="faraday-lessons-") as folder:
        print(json.dumps(measure(config_mod.load(args.config), runs=args.runs, work=Path(folder)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
