"""The frozen 10-task benchmark a Tier-3 proposal has to clear.

`docs/DAEMON.md` section 6: a change to prompts, harness or context configuration
is only worth anything if it does not make the system worse. "Worse" needs a
number, and the number needs a fixed set of tasks, so:

* `config/benchmark_tasks.yaml` is frozen and versioned; its digest travels with
  every result set.
* A comparison between two runs refuses when the digests differ. Scoring apples
  against oranges and calling one better is the failure mode this prevents.
* A single task that passed before and fails now is a regression, whatever the
  total says.

The benchmark itself is not run in CI: it needs the card and the roster. What is
tested here is the scoring, the freezing and the comparison, with injected
answers.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import runner as runner_mod

DEFAULT_TASKS = "config/benchmark_tasks.yaml"


def tasks_path(cfg: dict[str, Any]) -> Path:
    configured = config_mod.get(cfg, "benchmark", "tasks_file", default=DEFAULT_TASKS)
    return config_mod.REPO_ROOT / str(configured)


def load_tasks(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    import yaml
    from . import plugin_data

    target = Path(path) if path else config_mod.REPO_ROOT / DEFAULT_TASKS
    if not target.is_file():
        raise FileNotFoundError(f"no benchmark tasks at {target}")
    payload = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    tasks = payload.get("tasks") or []
    if not isinstance(tasks, list) or not tasks:
        raise ValueError(f"{target} has no tasks")
    for task in tasks:
        if not isinstance(task, dict) or not task.get("id") or not task.get("prompt"):
            raise ValueError(f"{target} has a task without an id or prompt: {task!r}")

    # When loading the default file, append plugin tasks in sorted plugin-name order
    is_default = path is None or Path(path).resolve() == (config_mod.REPO_ROOT / DEFAULT_TASKS).resolve()
    if is_default:
        seen_ids = {str(t["id"]) for t in tasks}
        for plugin_file in plugin_data.files(plugin_data.BENCHMARK_TASKS):
            plugin_payload = yaml.safe_load(plugin_file.read_text(encoding="utf-8")) or {}
            plugin_tasks = plugin_payload.get("tasks") or []
            if not isinstance(plugin_tasks, list):
                continue
            for task in plugin_tasks:
                if not isinstance(task, dict) or not task.get("id") or not task.get("prompt"):
                    raise ValueError(f"{plugin_file} has a task without an id or prompt: {task!r}")
                tid = str(task["id"])
                if tid in seen_ids:
                    raise ValueError(f"{plugin_file}: task id {tid!r} is already used")
                seen_ids.add(tid)
                tasks.append(task)

    # Digest: sha256 over core file bytes + each plugin file bytes
    digest_input = target.read_bytes()
    if is_default:
        for plugin_file in plugin_data.files(plugin_data.BENCHMARK_TASKS):
            digest_input += plugin_file.read_bytes()
    digest = hashlib.sha256(digest_input).hexdigest()[:16]

    return {
        "version": int(payload.get("version") or 1),
        "frozen": str(payload.get("frozen") or ""),
        "digest": digest,
        "path": str(target),
        "tasks": tasks,
    }


def normalise(text: str) -> str:
    return " ".join((text or "").split())


def score_task(
    task: dict[str, Any],
    answer: str,
    *,
    verify: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One answer, one verdict: the gate first, then the task's own constraints."""
    reasons: list[str] = []
    text = answer or ""
    if not text.strip():
        # An empty answer satisfies every substring rule it does not contain.
        return {
            "id": str(task["id"]),
            "title": str(task.get("title") or task["id"]),
            "passed": False,
            "gated": bool(task.get("language")),
            "reasons": ["the answer was empty"],
            "artifacts": [],
        }
    gated = True
    artifacts: list[dict[str, Any]] = []
    language = str(task.get("language") or "").strip()
    if language:
        gate = verify or runner_mod.gate
        try:
            verdict = gate(text, model="benchmark", task_id=str(task["id"]))
        except Exception as exc:  # noqa: BLE001 - a broken gate is a failed task
            verdict = {"passed": False, "artifacts": [], "reason": f"gate error: {exc}"}
        gated = bool(verdict.get("passed"))
        artifacts = list(verdict.get("artifacts") or [])
        if not gated:
            reasons.append(str(verdict.get("reason") or "the gate rejected it"))
        else:
            languages = {str(entry.get("language") or "") for entry in artifacts}
            if language not in languages:
                reasons.append(f"no {language} artifact in the answer")
    flat = normalise(text).lower()
    for needle in task.get("must_include") or []:
        if normalise(str(needle)).lower() not in flat:
            reasons.append(f"missing {needle!r}")
    for needle in task.get("must_not_include") or []:
        if normalise(str(needle)).lower() in flat:
            reasons.append(f"contains forbidden {needle!r}")
    return {
        "id": str(task["id"]),
        "title": str(task.get("title") or task["id"]),
        "passed": not reasons,
        "gated": bool(language),
        "reasons": reasons,
        "artifacts": [entry.get("sha256") for entry in artifacts],
    }


def run(
    cfg: dict[str, Any],
    *,
    tasks: dict[str, Any] | None = None,
    answers: dict[str, str] | None = None,
    run_agent: Callable[..., dict[str, Any]] | None = None,
    verify: Callable[..., dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Score the frozen set. Answers may be injected; otherwise the roster runs."""
    frozen = tasks or load_tasks(tasks_path(cfg))
    moment = now or datetime.now(UTC)
    results: list[dict[str, Any]] = []
    for task in frozen["tasks"]:
        answer = ""
        source = "injected"
        if answers is not None:
            answer = str(answers.get(task["id"], ""))
        else:
            source = "roster"
            asker = run_agent or (lambda **kwargs: runner_mod.run_agent(cfg, **kwargs))
            report = asker(
                agent=str(task.get("agent") or "builder"),
                task_id=str(task.get("task") or "verified_artifact"),
                request=str(task["prompt"]),
            )
            answer = str(report.get("text") or "")
        scored = score_task(task, answer, verify=verify)
        scored["source"] = source
        results.append(scored)
    passed = sum(1 for result in results if result["passed"])
    return {
        "ok": True,
        "at": moment.isoformat(),
        "digest": frozen["digest"],
        "version": frozen["version"],
        "tasks": len(results),
        "passed": passed,
        "score": round(passed / len(results), 4) if results else 0.0,
        "results": results,
    }


def save(cfg: dict[str, Any], report: dict[str, Any], *, directory: str | os.PathLike[str] | None = None) -> Path:
    configured = directory or config_mod.get(cfg, "benchmark", "runs_dir", default="benchmark")
    target = Path(configured)
    if not target.is_absolute():
        target = config_mod.data_dir(cfg) / target
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"run-{report['at'].replace(':', '').replace('-', '')[:15]}-{report['digest'][:6]}.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return path


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """A regression is one task that used to pass. The total cannot hide it."""
    if before.get("digest") != after.get("digest"):
        return {
            "ok": False,
            "reason": (
                "the task file changed between these runs "
                f"({before.get('digest')} != {after.get('digest')}); "
                "freeze a version before comparing, or the numbers mean nothing"
            ),
            "regressions": [],
        }
    prior = {str(result["id"]): bool(result["passed"]) for result in before.get("results") or []}
    now = {str(result["id"]): bool(result["passed"]) for result in after.get("results") or []}
    regressions = sorted(task for task, passed in prior.items() if passed and not now.get(task, False))
    improvements = sorted(task for task, passed in now.items() if passed and not prior.get(task, False))
    return {
        "ok": not regressions,
        "reason": "" if not regressions else f"{len(regressions)} task(s) regressed",
        "regressions": regressions,
        "improvements": improvements,
        "score_before": before.get("score"),
        "score_after": after.get("score"),
        "digest": after.get("digest"),
    }
