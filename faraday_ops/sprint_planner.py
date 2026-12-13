"""Sprint monitor thread, prompt builder, dispatchers and control flags."""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import autonomy as autonomy_mod
from . import budget as budget_mod
from . import config as config_mod
from . import goals as goals_mod
from . import initiative as initiative_mod
from . import journal as journal_mod
from . import plugin_api
from . import work_queue as queue_mod
from .sprint_context import (
    DEFAULT_PLANNING_COOLDOWN_S,
    DEFAULT_SPRINT_COOLDOWN_S,
    SKIP_NAME,
    SprintContext,
    write_heartbeat,
)
from .sprint_lease import acquire, read_lease


def _sprint_mod() -> Any:
    return sys.modules.get("faraday_ops.sprint")


class _SprintMonitor:
    """Keep the heartbeat moving and fold GPU samples into the day.

    A thread, because dispatch blocks. Sampling only before and after a run is
    what made a 20-minute generation count as the five-minute cap on the gap; a
    sample every `gpu_sample_s` (15 by default) is the plan's measurement. The
    heartbeat is written from the same beat so a reader can tell "working" from
    "crashed" without asking the model anything.
    """

    def __init__(
        self,
        *,
        cfg: dict[str, Any],
        ctx: SprintContext,
        job: dict[str, Any],
        run_path: Path,
        interval: float,
        sampler: Callable[[], budget_mod.GpuSample],
        record: Callable[..., dict[str, Any]],
        started_at: str,
    ) -> None:
        self.cfg = cfg
        self.ctx = ctx
        self.job = job
        self.run_path = run_path
        self.interval = interval
        self.sampler = sampler
        self.record = record
        self.started_at = started_at
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"gpu-{ctx.run_id}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def beat(self) -> None:
        """One beat; any failure is an error line, never a dead thread.

        A dead monitor stops renewing the lease (which then expires mid-sprint)
        and stops moving `ctx.gpu_minutes`, so the per-sprint cap goes blind.
        """
        try:
            self._beat()
        except Exception as exc:  # noqa: BLE001 - a monitor must not die
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def _beat(self) -> None:
        facade = _sprint_mod()
        acquire_fn = getattr(facade, "acquire", acquire)
        heartbeat_fn = getattr(facade, "write_heartbeat", write_heartbeat)
        if self.ctx.lease_path is not None:
            # Renew only while we are still the holder. If an interactive session
            # took it — or it was released from outside — record that and let the
            # next `ctx.check()` abort; never recreate a lease somebody else owns.
            holder = str((read_lease(self.ctx.lease_path) or {}).get("owner") or "")
            if holder != self.ctx.lease_owner:
                self.errors.append(f"lease moved to {holder or 'nobody'}")
            else:
                renewed = acquire_fn(
                    self.ctx.lease_path,
                    self.ctx.lease_owner,
                    ttl_s=self.ctx.lease_ttl_s,
                )
                if not renewed.get("ok"):
                    self.errors.append(str(renewed.get("reason") or "lease renew refused"))
        try:
            # Credit this monitor's own interval, not record_sample's 15 s
            # default: the first beat of a run has no previous reading to
            # measure a gap from, and a fresh day must not be billed a quarter
            # minute for a sprint that has just started.
            record = self.record(self.cfg, sample=self.sampler(), seconds=self.interval)
        except Exception as exc:  # noqa: BLE001 - a monitor must not kill the sprint
            self.errors.append(f"{type(exc).__name__}: {exc}")
            return
        self.ctx.gpu_minutes = float(record.get("minutes") or self.ctx.gpu_minutes)
        heartbeat_fn(
            self.cfg,
            self.ctx,
            job=self.job,
            started_at=self.started_at,
            run_path=self.run_path,
        )

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.beat()


def journal(cfg: dict[str, Any], record: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> None:
    target = Path(path) if path else queue_mod.journal_path(cfg)
    journal_mod.write(target, record)


def planning_cooldown_s(cfg: dict[str, Any]) -> float:
    return float(
        config_mod.get(
            cfg,
            "daemon",
            "planning_cooldown_s",
            default=DEFAULT_PLANNING_COOLDOWN_S,
        )
    )


def planning_enabled(cfg: dict[str, Any]) -> bool:
    return bool(config_mod.get(cfg, "daemon", "planning_enabled", default=False))


def _recent_journal(cfg: dict[str, Any], limit: int = 10) -> list[str]:
    """What the deterministic queue just did, without dumping the whole journal."""
    path = queue_mod.journal_path(cfg)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    produced: list[str] = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        action = str(record.get("action") or record.get("event") or "record")
        job = str(record.get("job") or "")
        at = str(record.get("at") or "")[:19]
        # No detail text: a stale-order line can carry a customer's title, and a
        # prompt is a place text leaves the machine. The job id is enough history.
        produced.append(" ".join(part for part in (at, action, job) if part))
    return produced


def _planning_prompt(cfg: dict[str, Any], job: dict[str, Any]) -> str:
    """A deep-thinking prompt, using objective facts and no private goal notes."""
    amod = getattr(_sprint_mod(), "autonomy_mod", autonomy_mod)
    goals_file = goals_mod.load(cfg)
    goals = goals_file.goals
    lines = [
        (
            "Deep thinking round. The deterministic action list is empty: there is no "
            "stale order, margin alert, research request, open owner decision or "
            "pending initiative action to execute."
        ),
        "",
        (
            "Primary objectives (from the owner's goals file; private notes are not "
            "included):"
        ),
    ]
    for goal in goals:
        parts = [f"- {goal.id}: {goal.title}"]
        if goal.metric:
            parts.append(f"metric={goal.metric}")
        if goal.target:
            parts.append(f"target={goal.target}")
        if goal.horizon:
            parts.append(f"horizon={goal.horizon}")
        if goal.source:
            parts.append(f"source={goal.source}")
        parts.append(f"weight={goal.weight:g}")
        lines.append("; ".join(parts))
    rows = amod.coverage(goals)
    uncovered = [row["facet"] for row in rows.values() if not row["covered"]]
    if uncovered:
        lines.extend(["", "Facets with no goal at all right now: " + ", ".join(uncovered)])
    lines.append(
        "Facet coverage: "
        + ", ".join(f"{row['facet']}={len(row['goals'])}" for row in rows.values())
    )
    done = initiative_mod.recent(cfg)
    if done:
        lines.extend(["", "Recent initiative actions (newest last; do not repeat these):"])
        for item in done:
            lines.append(
                f"- {item['status']} {item['kind']} {item['goal']}: {item['title']}"
            )
    recent = _recent_journal(cfg)
    if recent:
        lines.extend(["", "Recent deterministic journal (newest last):"])
        lines.extend(f"- {line}" for line in recent)
    lines.extend(
        [
            "",
            (
                "Decide the next best concrete actions that serve these objectives. "
                "Do not re-rank or restate the existing queue; it is empty. Return only "
                "a fenced JSON array, at most 3 actions, in this shape:"
            ),
            (
                '[{"kind":"research","goal":"<goal id>","title":"...",'
                '"detail":"...","subject":"..."},'
                ' {"kind":"proposal","goal":"<goal id>","title":"...",'
                '"detail":"..."}]'
            ),
            (
                "A research action must be answerable from public sources and must name "
                "the subject to look up. A proposal action is a decision only the owner "
                "can make; name the evidence and the exact decision needed."
            ),
            (
                "No action may spend money, message a customer, publish, upload, change "
                "config, or edit the goals file. Do not invent a measurement: say what "
                "would prove the action worked. Prefer an action Faraday can complete "
                "without the owner, and do not repeat an action already done recently."
            ),
        ]
    )
    return "\n".join(lines)


def _active_research() -> Any:
    facade = _sprint_mod()
    if facade is not None:
        rm = getattr(facade, "research_mod", None)
        if rm is not None:
            return rm
    return next(iter(plugin_api.active().research_backends.values()), None)


def prompt_for(job: dict[str, Any], cfg: dict[str, Any] | None = None) -> str:
    """The task handed to a model: the job's own words, never the goals file.

    A planning round is the one exception: it needs the objectives it is planning
    for. It gets titles, metrics, targets and weights, never the owner's notes.

    The goals file is the family's and the company's intent; its notes stay on
    this machine. A job carries a goal *id*, which is enough to name the work.

    When `cfg` is given, a cached print brief for the job's subject is included
    with its source URLs. It is read from disk, never fetched: a prompt must not
    block a sprint on a search API.
    """
    if job.get("kind") == "planning_round" and cfg is not None:
        return _planning_prompt(cfg, job)
    title = str(job.get("title") or job.get("id") or "the next task")
    detail = str(job.get("detail") or job.get("payload") or "")

    goal = str(job.get("goal") or "")
    lines = [title]
    if goal:
        lines.append(f"Serves goal: {goal}")
    if detail:
        lines.append(f"Context: {detail}")
    if cfg is not None:
        subject = str((job.get("payload") or {}).get("subject") or "")
        research = _active_research()
        research_text = research.brief_text(cfg, subject) if subject and research is not None else ""
        if research_text:
            lines.append("Sourced print research \u2014 read it, cite it, do not assume more:")
            lines.append(research_text)
    lines.append(
        "Propose the smallest concrete next step. Name the files it touches, the "
        "command that would prove it, and what would make it wrong. Do not invent "
        "a measurement; say what you would measure."
    )
    return "\n".join(lines)


def _dispatch_runner(cfg: dict[str, Any], job: dict[str, Any], ctx: SprintContext) -> dict[str, Any]:
    """One roster agent, one task, one turn — the repo's existing contract."""
    from . import runner as runner_mod

    ctx.step("asking the roster agent", tool_call=True)
    report = runner_mod.run_agent(
        cfg,
        str(job.get("agent") or "architect"),
        str(job.get("task") or "design_review"),
        prompt_for(job, cfg),
    )
    tokens = int(report.get("tokens_total") or 0)
    if tokens:
        ctx.add_tokens(tokens)
    ctx.step("model answered")
    return {
        "outcome": "needs_owner" if report.get("ok") else "blocked",
        "title": f"Proposal: {job.get('title') or job.get('id')}",
        "detail": str(report.get("text") or report.get("reason") or ""),
        "reason": str(report.get("reason") or ""),
        "tokens": tokens,
    }


def _dispatch_planner(cfg: dict[str, Any], job: dict[str, Any], ctx: SprintContext) -> dict[str, Any]:
    """One deep-thinking turn, then the actions are written before the lease ends."""
    from . import runner as runner_mod

    ctx.step("deep thinking round", tool_call=True)
    report = runner_mod.run_agent(
        cfg,
        str(job.get("agent") or "architect"),
        str(job.get("task") or "design_review"),
        prompt_for(job, cfg),
    )
    tokens = int(report.get("tokens_total") or 0)
    if tokens:
        ctx.add_tokens(tokens)
    if not report.get("ok"):
        return {
            "outcome": "blocked",
            "reason": str(report.get("reason") or "the planning model returned no answer"),
            "tokens": tokens,
        }
    text = str(report.get("text") or "")
    plan = initiative_mod.record_plan(
        cfg,
        text,
        goals_file=goals_mod.load(cfg),
        fallback_goal=str(job.get("goal") or ""),
    )
    ctx.step("actions recorded")
    fresh_ids = set(plan.get("accepted") or [])
    accepted = [item for item in plan.get("actions") or [] if item.get("id") in fresh_ids]
    if not accepted:
        if plan.get("duplicates"):
            return {
                "outcome": "needs_owner",
                "owner_item": False,
                "title": "Planning round found no new action",
                "detail": "The proposed actions are already on the list.",
                "reason": "",
                "tokens": tokens,
            }
        if plan.get("empty"):
            return {
                "outcome": "needs_owner",
                "owner_item": False,
                "title": "Planning round found no new action",
                "detail": "The model returned an empty action list.",
                "reason": "",
                "tokens": tokens,
            }
        return {
            "outcome": "needs_owner",
            "owner_item": True,
            "title": "Planning round needs a review",
            "detail": text or str(plan.get("reason") or "no action could be validated"),
            "reason": str(plan.get("reason") or ""),
            "tokens": tokens,
        }
    titles = "; ".join(str(item.get("title") or item.get("id") or "") for item in accepted[:5])
    return {
        "outcome": "needs_owner",
        "owner_item": False,
        "title": "Planning round recorded actions",
        "detail": f"Recorded {len(accepted)} action(s): {titles}",
        "reason": "",
        "tokens": tokens,
    }


def stop_requested(cfg: dict[str, Any]) -> bool:
    return config_mod.data_dir(cfg).joinpath("STOP").exists()


def skip_requested(cfg: dict[str, Any]) -> bool:
    return queue_mod.journal_path(cfg).parent.joinpath(SKIP_NAME).exists()


def clear_skip(cfg: dict[str, Any]) -> None:
    try:
        queue_mod.journal_path(cfg).parent.joinpath(SKIP_NAME).unlink()
    except OSError:
        pass


def sprint_cooldown_s(cfg: dict[str, Any]) -> float:
    return float(
        config_mod.get(cfg, "daemon", "sprint_cooldown_s", default=DEFAULT_SPRINT_COOLDOWN_S)
    )
