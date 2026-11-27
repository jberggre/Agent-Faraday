"""Goals the owner writes by hand, and the rule that a job must name one.

`FARADAY-GOALS.md` in the checkout (gitignored, so it never reaches the public repo)
is not source code:
it is the family's and the company's intent, edited whenever it changes. Faraday
reads it and never writes it, so an edit is never clobbered by a run.

Parsing is deliberately forgiving. A person typing a goal at the end of a day
will write prose, an unknown key, or a bullet with a missing colon, and none of
those should be fatal:

* unknown keys and prose are notes;
* a goal with no `metric`/`source` is *context* — it reaches the digest and the
  planner, but it cannot be scored, and it is never silently scored as zero;
* a malformed bullet is a warning with a line number, reported by
  `goals --check` and in the digest, and skipped;
* a missing file is *hygiene-only mode*, said out loud rather than treated as
  "no goals, so do anything".

This module holds the eligibility rule too, because it is the reason the file
exists: a job that names neither a goal nor a hygiene reason is not run. Without
that rule an idle daemon drifts into improving itself, which is Tier 3 work and
nobody's goal.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from .graph import Graph
from .optional import pack


DEFAULT_PATH = "FARADAY-GOALS.md"
# The same escape hatch `FARADAY_DATA_DIR` gives the databases: a test, or a hub
# that keeps the file somewhere else, says so in the environment.
GOALS_ENV = "FARADAY_GOALS_FILE"
SOURCES = (
    "margins",
    "orders",
    "ledger",
    "revenue",
    "gate",
    "catalogue",
    "sites",
    "bench",
    "release",
    "sidejobs",
)
# Categories that mean "this money is not explained yet" in a ledger book.
UNEXPLAINED_CATEGORIES = ("uncategorized", "uncategorised", "unknown", "unexplained", "misc")
DEFAULT_RELEASE_CHECKLIST = "docs/release/CHECKLIST.md"
KNOWN_KEYS = {
    "metric",
    "target",
    "horizon",
    "source",
    "weight",
    "note",
    "notes",
    "owner",
    "tier",
    "facet",
    "direction",
}
HEADING = re.compile(r"^##\s+(.+?)\s*#*\s*$")
BULLET = re.compile(r"^\s*[-*]\s*([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*?)\s*$")
LOOSE_BULLET = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Job tiers, applied before the score so arithmetic cannot outrank a live hole.
TIERS = {
    "security": 0,
    "broken_build": 1,
    "revenue": 2,
    "capability": 3,
    "architecture": 4,
}
TIER_NAMES = {rank: name for name, rank in TIERS.items()}


def _slug(text: str) -> str:
    lowered = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return lowered or "goal"


def _group_of(title: str) -> str:
    lowered = title.lower()
    for group in ("company", "family", "household"):
        if lowered.startswith(group):
            return "family" if group == "household" else group
    return ""


def goals_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    override = os.environ.get(GOALS_ENV)
    if override:
        return Path(override).expanduser()
    chosen = Path(str(config_mod.get(cfg, "daemon", "goals_file", default=DEFAULT_PATH))).expanduser()
    # A relative path is the copy kept in the checkout (gitignored), not a
    # path relative to wherever the daemon happened to start.
    return chosen if chosen.is_absolute() else config_mod.REPO_ROOT / chosen


@dataclass
class Goal:
    """One `##` section, and whatever could be read out of it."""

    id: str
    title: str
    line: int
    group: str = ""
    metric: str = ""
    target: str = ""
    horizon: str = ""
    source: str = ""
    weight: float = 1.0
    facet: str = ""
    direction: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def target_value(self) -> float | None:
        """The number in `target`: `0`, `80%`, `>80%` and `>= 0.6` all read."""
        text = str(self.target or "").strip()
        text = text.lstrip("<>=≥≤ ").rstrip("% ").strip()
        try:
            return float(text)
        except (TypeError, ValueError):
            return None

    @property
    def wants_up(self) -> bool:
        """True when more is better: `direction: up`, or a `>` target."""
        if self.direction in ("up", "down"):
            return self.direction == "up"
        return str(self.target or "").strip().startswith((">", "≥"))

    @property
    def scorable(self) -> bool:
        """Can this goal move a score? A wish is context, not a weight."""
        return bool(self.metric) and self.source in SOURCES and self.target_value is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "line": self.line,
            "group": self.group,
            "metric": self.metric,
            "target": self.target,
            "target_value": self.target_value,
            "direction": "up" if self.wants_up else "down",
            "horizon": self.horizon,
            "source": self.source,
            "weight": self.weight,
            "facet": self.facet,
            "notes": list(self.notes),
            "scorable": self.scorable,
        }


@dataclass
class GoalsFile:
    path: Path
    goals: list[Goal] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    context: list[str] = field(default_factory=list)
    missing: bool = False
    checksum: str = ""
    text: str = ""

    @property
    def mode(self) -> str:
        return "hygiene-only" if self.missing or not self.goals else "goals"

    @property
    def scorable(self) -> list[Goal]:
        return [goal for goal in self.goals if goal.scorable]

    @property
    def ok(self) -> bool:
        return not self.missing and not self.warnings

    def by_id(self) -> dict[str, Goal]:
        return {goal.id: goal for goal in self.goals}

    def for_source(self, source: str) -> Goal | None:
        for goal in self.goals:
            if goal.source == source:
                return goal
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "mode": self.mode,
            "missing": self.missing,
            "checksum": self.checksum,
            "goals": [goal.as_dict() for goal in self.goals],
            "scorable": len(self.scorable),
            "context": list(self.context),
            "warnings": list(self.warnings),
        }


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def parse(text: str, *, path: str | os.PathLike[str] | None = None) -> GoalsFile:
    """Read the Markdown. Never raises for anything a human might type."""
    target = Path(path) if path else Path(DEFAULT_PATH)
    parsed = GoalsFile(path=target, text=text, checksum=checksum(text or ""))
    current: Goal | None = None
    seen: set[str] = set()

    def finish() -> None:
        nonlocal current
        if current is None:
            return
        if current.source and current.source not in SOURCES:
            parsed.warnings.append(
                {
                    "line": current.line,
                    "message": (
                        f"goal {current.id!r} names unknown source {current.source!r}; "
                        f"known sources are {', '.join(SOURCES)} — kept as context"
                    ),
                }
            )
            current.source = ""
        if current.metric and current.target_value is None:
            parsed.warnings.append(
                {
                    "line": current.line,
                    "message": (
                        f"goal {current.id!r} has metric {current.metric!r} and no numeric "
                        "target; kept as context"
                    ),
                }
            )
        if current.horizon and not DATE.match(current.horizon):
            parsed.warnings.append(
                {
                    "line": current.line,
                    "message": f"goal {current.id!r} horizon {current.horizon!r} is not YYYY-MM-DD",
                }
            )
        parsed.goals.append(current)
        current = None

    for number, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.rstrip()
        heading = HEADING.match(line)
        if heading:
            finish()
            title = heading.group(1).strip()
            base = _slug(title)
            unique, suffix = base, 2
            while unique in seen:
                unique = f"{base}-{suffix}"
                suffix += 1
            seen.add(unique)
            current = Goal(id=unique, title=title, line=number, group=_group_of(title))
            continue

        if not line.strip() or line.lstrip().startswith(("#", "---", "<!--")):
            continue

        bullet = BULLET.match(line)
        if bullet and current is not None:
            key = bullet.group(1).lower()
            value = bullet.group(2).strip()
            if not value:
                parsed.warnings.append(
                    {"line": number, "message": f"`{key}` has no value; skipped"}
                )
                continue
            if key == "metric":
                current.metric = value
            elif key == "target":
                current.target = value
            elif key == "horizon":
                current.horizon = value
            elif key == "source":
                current.source = value.lower()
            elif key == "facet":
                current.facet = value.lower()
            elif key == "direction":
                chosen = value.lower()
                if chosen in ("up", "higher", "increase", "more"):
                    current.direction = "up"
                elif chosen in ("down", "lower", "decrease", "less"):
                    current.direction = "down"
                else:
                    parsed.warnings.append(
                        {"line": number, "message": f"direction {value!r} is not up or down; ignored"}
                    )
            elif key == "weight":
                try:
                    current.weight = max(0.0, float(value))
                except ValueError:
                    parsed.warnings.append(
                        {
                            "line": number,
                            "message": f"weight {value!r} is not a number; using 1.0",
                        }
                    )
            elif key in ("note", "notes"):
                current.notes.append(value)
            elif key not in KNOWN_KEYS:
                # An unknown key is the owner thinking out loud. Keep it.
                current.notes.append(f"{key}: {value}")
            continue

        loose = LOOSE_BULLET.match(line)
        if loose:
            if current is None:
                # The preamble ("here is how to write these") is notes, not a
                # typo. Only a bullet inside a goal is a malformed goal bullet.
                parsed.context.append(line.strip())
                continue
            message = f"bullet without `key: value`: {loose.group(1)[:80]!r}"
            parsed.warnings.append({"line": number, "message": message})
            current.notes.append(loose.group(1).strip())
            continue

        if current is None:
            parsed.context.append(line.strip())
        else:
            current.notes.append(line.strip())

    finish()
    if not parsed.goals:
        parsed.warnings.append(
            {"line": 0, "message": "no `##` goals found; this file cannot steer anything yet"}
        )
    return parsed


def load(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    text: str | None = None,
) -> GoalsFile:
    """Read the file, or report it absent. A missing file is a stated mode."""
    target = goals_path(cfg, path)
    if text is not None:
        return parse(text, path=target)
    try:
        content = target.read_text(encoding="utf-8")
    except OSError as exc:
        return GoalsFile(path=target, missing=True, context=[f"cannot read {target}: {exc}"])
    return parse(content, path=target)


class Cache:
    """Re-read on mtime or size change, so an edit lands on the next tick.

    A 5 KB file is cheap enough to read every time, but parsing every 60 s and
    calling it "changed" would re-print the same warnings in every digest. The
    signature is (mtime_ns, size); the checksum says whether the bytes differ.
    """

    def __init__(self, cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> None:
        self.cfg = cfg
        self.path = goals_path(cfg, path)
        self._signature: tuple[int, int] | None = None
        self._file: GoalsFile | None = None

    def get(self) -> tuple[GoalsFile, bool]:
        try:
            stat = self.path.stat()
            signature: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            signature = None
        if signature is not None and signature == self._signature and self._file is not None:
            return self._file, False
        previous = self._file.checksum if self._file else ""
        current = load(self.cfg, path=self.path)
        self._signature = signature
        self._file = current
        return current, bool(current.checksum and current.checksum != previous)


# --------------------------------------------------------------------------
# Eligibility
# --------------------------------------------------------------------------
def eligibility(job: dict[str, Any], goals: GoalsFile) -> dict[str, Any]:
    """May this job run at all? A goal, or a stated hygiene reason."""
    goal_id = str(job.get("goal") or "")
    hygiene = str(job.get("hygiene") or "")
    if goal_id:
        goal = goals.by_id().get(goal_id)
        if goal is None:
            return {
                "eligible": False,
                "goal": goal_id,
                "weight": 0.0,
                "reason": (
                    f"goal {goal_id!r} is no longer in {goals.path.name}; "
                    "the job waits and the digest names it"
                ),
            }
        return {
            "eligible": True,
            "goal": goal_id,
            "weight": goal.weight if goal.scorable else 1.0,
            "reason": (
                f"serves goal {goal_id!r}"
                if goal.scorable
                else f"serves goal {goal_id!r} (context goal; weight 1.0)"
            ),
        }
    if hygiene:
        return {"eligible": True, "goal": None, "weight": 1.0, "reason": f"hygiene: {hygiene}"}
    return {
        "eligible": False,
        "goal": None,
        "weight": 0.0,
        "reason": "names no goal and no hygiene reason",
    }


def annotate(jobs: list[dict[str, Any]], goals: GoalsFile) -> list[dict[str, Any]]:
    """Add the eligibility verdict and goal weight to each job, in place copy."""
    enriched: list[dict[str, Any]] = []
    for job in jobs:
        verdict = eligibility(job, goals)
        enriched.append(
            {
                **job,
                "goal": verdict["goal"],
                "hygiene": job.get("hygiene") or "",
                "goal_weight": verdict["weight"],
                "eligible": verdict["eligible"],
                "eligibility": verdict["reason"],
            }
        )
    return enriched


# --------------------------------------------------------------------------
# Status: what the numbers say today
# --------------------------------------------------------------------------
def _measure(
    cfg: dict[str, Any],
    metric: str,
    source: str,
    *,
    now: datetime | None = None,
    book: Any = None,
    graph: Graph | None = None,
) -> dict[str, Any]:
    """A cheap measurement for the sources this machine can actually count."""
    moment = now or datetime.now(UTC)
    graph_measure = _GRAPH_MEASURES.get(source)
    if graph_measure is not None:
        return graph_measure(cfg, metric, moment, graph, book)
    extra = _MEASURES.get(source)
    if extra is not None:
        try:
            return extra(cfg, metric, moment)
        except (OSError, ValueError, sqlite3.Error) as exc:
            return {"measured": False, "value": None, "reason": f"{source} failed: {exc}"}
    return {
        "measured": False,
        "value": None,
        "reason": f"no cheap measurement for source {source!r} yet",
    }


def _gap(metric: str, source: str) -> dict[str, Any]:
    return {"measured": False, "value": None, "reason": f"no measurement for {source} metric {metric!r} yet"}


def _measure_sites(cfg: dict[str, Any], metric: str, moment: datetime) -> dict[str, Any]:
    from . import health as health_mod
    from . import sites as sites_mod

    if metric != "sites_not_live":
        return _gap(metric, "sites")
    rows = sites_mod.load()
    down = []
    for row in rows:
        finding = health_mod.check_site(str(row.get("health_url") or ""), label=row.get("slug"), timeout=2.0)
        if finding.severity is not health_mod.Severity.OK:
            down.append(str(row.get("slug")))
    reason = f"{len(down)} of {len(rows)} site(s) not live" + (f": {', '.join(down)}" if down else "")
    return {"measured": True, "value": float(len(down)), "reason": reason}


def _measure_bench(cfg: dict[str, Any], metric: str, moment: datetime) -> dict[str, Any]:
    from . import paths as paths_mod

    if metric != "agentic_pass_rate":
        return _gap(metric, "bench")
    reports = sorted(
        paths_mod.subdir("bench").glob("agentic-*/report.json"),
        key=lambda path: path.stat().st_mtime,
    )
    if not reports:
        return {
            "measured": False,
            "value": None,
            "reason": "no agentic benchmark report yet; run faraday benchmark --agentic --run",
        }
    report = json.loads(reports[-1].read_text(encoding="utf-8"))
    value = round(float(report.get("pass_rate") or 0.0) * 100.0, 1)
    return {"measured": True, "value": value, "reason": f"{value:g}% of {report.get('total', '?')} tasks ({reports[-1].parent.name})"}


def _measure_release(cfg: dict[str, Any], metric: str, moment: datetime) -> dict[str, Any]:
    if metric != "release_items_open":
        return _gap(metric, "release")
    configured = config_mod.get(cfg, "daemon", "release_checklist", default=DEFAULT_RELEASE_CHECKLIST)
    path = Path(str(configured)).expanduser()
    if not path.is_absolute():
        path = config_mod.REPO_ROOT / path
    if not path.is_file():
        return {"measured": False, "value": None, "reason": f"no release checklist at {path}"}
    text = path.read_text(encoding="utf-8")
    open_items = len(re.findall(r"^\s*[-*]\s+\[ \]", text, flags=re.M))
    done = len(re.findall(r"^\s*[-*]\s+\[[xX]\]", text, flags=re.M))
    return {"measured": True, "value": float(open_items), "reason": f"{open_items} open, {done} done in {path.name}"}


def _knowledge_rows(sql: str, params: tuple = ()) -> list[sqlite3.Row] | None:
    from . import knowledge as knowledge_mod

    path = knowledge_mod.resolve_db_path()
    if not path.is_file():
        return None
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return None


def _measure_gate(cfg: dict[str, Any], metric: str, moment: datetime) -> dict[str, Any]:
    if metric != "complex_model_success_rate":
        return _gap(metric, "gate")
    # The verifier gate logs every OpenSCAD model it checks; its pass rate is
    # the honest measure of "complex models come out right".
    rows = _knowledge_rows(
        "SELECT passed FROM verification_logs WHERE language = 'openscad' "
        "AND timestamp >= datetime('now', '-90 days')"
    )
    if rows is None:
        return {"measured": False, "value": None, "reason": "no verification log to read yet"}
    if not rows:
        return {"measured": False, "value": None, "reason": "no OpenSCAD model verified in 90 days"}
    passed = sum(1 for row in rows if row["passed"])
    value = round(100.0 * passed / len(rows), 1)
    return {"measured": True, "value": value, "reason": f"{passed} of {len(rows)} OpenSCAD models passed the gate in 90 days"}


def _measure_ledger(cfg: dict[str, Any], metric: str, moment: datetime) -> dict[str, Any]:
    if not metric.endswith("_unexplained_cents"):
        return _gap(metric, "ledger")
    book = metric.removesuffix("_unexplained_cents")
    path = config_mod.ledger_path(cfg)
    if not path.is_file():
        return {"measured": False, "value": None, "reason": f"no ledger at {path}"}
    marks = ",".join("?" for _ in UNEXPLAINED_CATEGORIES)
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        try:
            total = conn.execute(
                f"SELECT COALESCE(SUM(amount_cents), 0) FROM ledger_entries "
                f"WHERE book = ? AND lower(category) IN ({marks})",
                (book, *UNEXPLAINED_CATEGORIES),
            ).fetchone()[0]
        except sqlite3.OperationalError:
            return {"measured": False, "value": None, "reason": "the ledger has no entries table yet"}
    return {"measured": True, "value": float(total), "reason": f"{total} cents uncategorised in the {book} book"}


def _measure_sidejobs(cfg: dict[str, Any], metric: str, moment: datetime) -> dict[str, Any]:
    return {
        "measured": False,
        "value": None,
        "reason": "measured by the private sidejobs plugin once it is installed",
    }


# Measures that also read the graph or the order book:
# source -> fn(cfg, metric, moment, graph, book). A
# pack fills this (and `_MEASURES`) through `install` in `shop_goals`.
_GRAPH_MEASURES: dict[str, Any] = {}

_MEASURES = {
    "sites": _measure_sites,
    "bench": _measure_bench,
    "release": _measure_release,
    "gate": _measure_gate,
    "ledger": _measure_ledger,
    "sidejobs": _measure_sidejobs,
}


def status(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    book: Any = None,
    graph: Graph | None = None,
) -> dict[str, Any]:
    """Every goal with its number where one can be measured, and a reason where not."""
    current = load(cfg, path=path)
    rows: list[dict[str, Any]] = []
    for goal in current.goals:
        row = goal.as_dict()
        if not goal.scorable:
            row["measurement"] = {
                "measured": False,
                "value": None,
                "reason": "context goal: no metric/source pair to count",
            }
        else:
            row["measurement"] = _measure(
                cfg, goal.metric, goal.source, now=now, book=book, graph=graph
            )
            value = row["measurement"].get("value")
            # Most metrics are "lower is better" (items under a floor, orders
            # waiting); an upward goal (a pass rate) is met at or above target.
            if value is None or goal.target_value is None:
                row["met"] = None
            elif goal.wants_up:
                row["met"] = float(value) >= float(goal.target_value)
            else:
                row["met"] = float(value) <= float(goal.target_value)
        rows.append(row)
    return {
        "ok": not current.missing,
        "path": str(current.path),
        "mode": current.mode,
        "checksum": current.checksum,
        "goals": rows,
        "scorable": len(current.scorable),
        "warnings": list(current.warnings),
    }


# --------------------------------------------------------------------------
# Scaffold and backup
# --------------------------------------------------------------------------
def example_path() -> Path:
    return config_mod.REPO_ROOT / "config" / "goals.example.md"


def scaffold(
    cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    """Copy the example there only when nothing is there. Never overwrite."""
    target = goals_path(cfg, path)
    if target.exists():
        return {"ok": True, "created": False, "path": str(target), "reason": "already exists"}
    source = example_path()
    if not source.is_file():
        return {"ok": False, "created": False, "path": str(target), "reason": f"missing {source}"}
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return {"ok": True, "created": True, "path": str(target), "reason": "copied the example"}


def backup(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The file is outside git; the daily refresh keeps a dated copy."""
    source = goals_path(cfg, path)
    if not source.is_file():
        return {"ok": False, "reason": f"no goals file at {source}", "copied": None}
    stamp = local_stamp(cfg, now)
    target = config_mod.data_dir(cfg) / "goals-backup" / f"goals-{stamp}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return {"ok": True, "reason": "", "copied": str(target)}


def local_stamp(cfg: dict[str, Any], now: datetime | None = None) -> str:
    from .budget import local_now

    return local_now(cfg, now).date().isoformat()


# --------------------------------------------------------------------------
# Jobs a goal implies
# --------------------------------------------------------------------------
# Which specialist a gap in that source is worth asking (config/agents.yaml).
GOAL_AGENT = {
    "margins": ("architect", "design_review"),
    "orders": ("architect", "design_review"),
    "ledger": ("builder", "ledger_analysis"),
    "revenue": ("builder", "ledger_analysis"),
    "gate": ("architect", "failure_root_cause"),
    "catalogue": ("builder", "printable_model"),
    "sites": ("architect", "failure_root_cause"),
    "bench": ("architect", "design_review"),
    "release": ("architect", "design_review"),
    "sidejobs": ("builder", "ledger_analysis"),
}
REVENUE_SOURCES = ("margins", "orders", "ledger", "revenue")


def attach_goals(jobs: list[dict[str, Any]], goals: GoalsFile) -> list[dict[str, Any]]:
    """Give a job the goal that owns its source, when it has no goal of its own."""
    attached: list[dict[str, Any]] = []
    for job in jobs:
        goal_id = str(job.get("goal") or "")
        if not goal_id:
            candidate = goals.for_source(str(job.get("source") or ""))
            goal_id = candidate.id if candidate else ""
        attached.append({**job, "goal": goal_id})
    return attached


def jobs(
    cfg: dict[str, Any],
    goals: GoalsFile,
    *,
    now: datetime | None = None,
    status_report: dict[str, Any] | None = None,
    book: Any = None,
    graph: Graph | None = None,
) -> list[dict[str, Any]]:
    """A job per scorable goal that is measurable and not met.

    This is the work that makes the daemon work on the owner's goals rather than
    on its own backlog: the job's id names the goal, so the sprint runner's
    eligibility rule passes and the journal can answer "which goal was this for".

    The job carries the metric, the target and the measured value. It never
    carries the goal's notes: those are the family's, and a prompt is a place
    text leaves the machine.
    """
    report = (
        status_report
        if status_report is not None
        else status(cfg, path=goals.path, now=now, book=book, graph=graph)
    )
    produced: list[dict[str, Any]] = []
    for row in report.get("goals") or []:
        if not row.get("scorable"):
            continue
        measurement = row.get("measurement") or {}
        value = measurement.get("value")
        if not measurement.get("measured") or value is None:
            continue
        target = row.get("target_value")
        upward = row.get("direction") == "up"
        if target is None or (float(value) >= float(target) if upward else float(value) <= float(target)):
            continue
        agent, task = GOAL_AGENT.get(str(row.get("source")), ("architect", "design_review"))
        tier = TIERS["revenue"] if row.get("source") in REVENUE_SOURCES else TIERS["capability"]
        gap = abs(float(value) - float(target))
        # A percentage gap is in points; scale it so 10 points weigh like 1 unit.
        if upward and float(target) > 1.0:
            gap = gap / 10.0
        produced.append(
            {
                "id": f"goal:{row['id']}",
                "kind": "goal_gap",
                # Matches work_queue.PREPARE. This module must not import the
                # queue: the queue imports it, and a cycle here would be silent.
                "class": "prepare",
                "title": (
                    f"{row['metric']} is {value:g} against a target of {target:g}"
                    + (f" by {row['horizon']}" if row.get("horizon") else "")
                ),
                "value": round(min(9.0, 3.0 + gap), 2),
                "age_hours": None,
                "score": round(min(9.0, 3.0 + gap), 2),
                "payload": {
                    "goal": row["id"],
                    "metric": row["metric"],
                    "value": value,
                    "target": target,
                },
                "tier": tier,
                "source": str(row.get("source") or ""),
                "hygiene": "",
                "goal": str(row["id"]),
                "needs_model": True,
                "agent": agent,
                "task": task,
                "detail": (
                    f"Metric {row['metric']} is {value:g}; the target is {target:g}. "
                    "Propose one concrete change and how to measure it."
                ),
            }
        )
    return produced


_shop_goals = pack("shop_goals")
if _shop_goals is not None:
    _shop_goals.install(sys.modules[__name__])
