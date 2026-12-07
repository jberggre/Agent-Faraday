"""What Faraday is missing, found by reading its own evidence.

Self-assessment without a model: every candidate here is a row this repository
already contains - a `[planned]` marker, a roster entry whose module does not
exist, a module with no dedicated test file, a failed verification, an error in
the autonomy journal, a provider that keeps timing out. Nothing is inferred from
a vibe, and every candidate carries the evidence that produced it.

Candidates are scored `impact x confidence / risk`, and a candidate is either
`build` (a patch an agent may attempt) or `plan_only` (a design target that
needs the owner, hardware or a credential). The night shift only hands off
`build` items whose files pass `rails`.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import journal as journal_mod
from . import offload as offload_mod
from . import plugin_api

PLANNED_RE = re.compile(r"\[planned\]", re.IGNORECASE)
DOC_FILES = ("README.md", "ARCHITECTURE.md", "SOUL.md")
# A module with a test file named after it has a home for its behaviour; one
# without is the cheap, safe next patch.
TEST_PREFIX = "test_"
MAX_PLANNED_EVIDENCE = 12


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "item"


def _candidate(
    *,
    item_id: str,
    title: str,
    why: str,
    evidence: str,
    files: list[str],
    acceptance: list[list[str]],
    impact: float,
    confidence: float,
    risk: float,
    item_class: str = "build",
    blocked_reason: str = "",
) -> dict[str, Any]:
    score = round(impact * confidence / max(1.0, risk), 2)
    return {
        "id": item_id,
        "title": title,
        "why": why,
        "evidence": evidence,
        "files": files,
        "acceptance": acceptance,
        "impact": impact,
        "confidence": confidence,
        "risk": risk,
        "score": score,
        "class": item_class,
        "blocked_reason": blocked_reason,
        "source": "gap_scan",
    }


def planned_markers(root: Path) -> list[dict[str, str]]:
    """Every `[planned]` line in the documents that carry status claims."""
    found: list[dict[str, str]] = []
    for name in DOC_FILES:
        path = root / name
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PLANNED_RE.search(line):
                found.append({"doc": name, "line": str(number), "text": line.strip()[:180]})
    for path in sorted((root / "docs").glob("*.md")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PLANNED_RE.search(line):
                found.append(
                    {"doc": f"docs/{path.name}", "line": str(number), "text": line.strip()[:180]}
                )
    return found


def untested_modules(root: Path) -> list[str]:
    """Modules with no `tests/test_<module>.py`, in alphabetical order."""
    package = root / "faraday_ops"
    tests = root / "tests"
    if not package.is_dir():
        return []
    existing = {path.stem for path in tests.glob("test_*.py")} if tests.is_dir() else set()
    missing: list[str] = []
    for path in sorted(package.glob("*.py")):
        if path.stem in {"__init__", "__main__"}:
            continue
        if f"{TEST_PREFIX}{path.stem}" not in existing:
            missing.append(path.stem)
    return missing


def missing_requirements(root: Path) -> list[dict[str, str]]:
    """Roster `requires:` paths that are not in the checkout."""
    path = root / "config" / "agents.yaml"
    if not path.is_file():
        return []
    try:
        import yaml

        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - a malformed roster must not stop the scan
        return []
    missing: list[dict[str, str]] = []
    for agent, spec in (loaded.get("agents") or {}).items():
        for requirement in (spec or {}).get("requires") or []:
            if not (root / str(requirement)).exists():
                missing.append({"agent": str(agent), "path": str(requirement)})
    return missing


def verification_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    """Pass rate and failure rows from the gate's own table, read-only."""
    path = config_mod.data_dir(cfg) / "knowledge.db"
    if not path.is_file():
        return {"measured": False, "reason": "knowledge.db does not exist yet"}
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error as exc:
        return {"measured": False, "reason": f"could not open knowledge.db: {exc}"}
    try:
        total = connection.execute("SELECT COUNT(*) FROM verification_logs").fetchone()[0]
        failed = connection.execute(
            "SELECT language, model, COUNT(*) FROM verification_logs "
            "WHERE passed = 0 GROUP BY language, model ORDER BY COUNT(*) DESC LIMIT 10"
        ).fetchall()
    except sqlite3.Error as exc:
        return {"measured": False, "reason": f"verification_logs is unreadable: {exc}"}
    finally:
        connection.close()
    return {
        "measured": True,
        "rows": int(total),
        "passed": int(total) - sum(int(row[2]) for row in failed),
        "failures": [
            {"language": str(row[0]), "model": str(row[1] or ""), "count": int(row[2])}
            for row in failed
        ],
    }


def autonomy_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    """Faults, guard refusals and legacy unattributed lines, counted apart.

    A refusal is the rails working: the desk was in use, the lease was held, the
    job named no goal. Counting those as errors made the backlog chase
    `desk busy: desk in use (idle 0s)` as if it were a defect. A line written
    before every writer stamped an action cannot be attributed at all, so it is
    reported with that disposition instead of being folded into a bucket called
    `error` that named no handler.
    """
    path = config_mod.data_dir(cfg) / "autonomy.jsonl"
    if not path.is_file():
        return {"measured": False, "reason": "no autonomy journal yet"}
    errors: Counter[str] = Counter()
    refusals: Counter[str] = Counter()
    pre_fix: Counter[str] = Counter()
    unattributed: list[dict[str, Any]] = []
    first_pre_fix = last_pre_fix = ""
    ticks = 0
    # The newest TAIL_BYTES only: this runs on every mission turn, and the
    # journal grows for as long as the daemons run.
    for line in journal_mod.tail_lines(path):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        ticks += 1
        if record.get("ok") is not False:
            continue
        action = journal_mod.action_of(record)
        if journal_mod.is_pre_fix(record):
            pre_fix[(action or journal_mod.UNATTRIBUTED)[:80]] += 1
            stamp = str(record.get("at") or "")
            first_pre_fix = first_pre_fix or stamp
            last_pre_fix = stamp or last_pre_fix
        elif journal_mod.is_refusal(record):
            refusals[(str(record.get("reason") or action or "refused"))[:80]] += 1
        elif not action:
            unattributed.append(
                {
                    "at": str(record.get("at") or ""),
                    "reason": str(record.get("reason") or ""),
                    "disposition": journal_mod.PRE_FIX_DISPOSITION,
                }
            )
        else:
            errors[action[:80]] += 1
    return {
        "measured": True,
        "lines": ticks,
        "errors": dict(errors),
        "refusals": dict(refusals),
        "pre_fix": {
            "count": sum(pre_fix.values()),
            "by_action": dict(pre_fix),
            "first_at": first_pre_fix,
            "last_at": last_pre_fix,
            "disposition": journal_mod.PRE_FIX_DISPOSITION if pre_fix else "",
        },
        "unattributed": {
            "count": len(unattributed),
            "disposition": journal_mod.PRE_FIX_DISPOSITION if unattributed else "",
            "lines": unattributed[-journal_mod.MAX_UNATTRIBUTED_IN_REPORT :],
        },
    }


def offload_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    """Which free agents kept failing, from the runner's own transcripts."""
    try:
        board = offload_mod.scoreboard(cfg, days=7)
    except Exception as exc:  # noqa: BLE001 - a scan must not fail the shift
        return {"measured": False, "reason": f"scoreboard unavailable: {exc}"}
    per_provider: dict[str, Any] = {}
    for name, entry in (board.get("providers") or {}).items():
        per_provider[str(name)] = {
            "runs": int(entry.get("runs") or 0),
            "ok": int(entry.get("ok") or 0),
            "blocked": int(entry.get("blocked") or 0),
            "timed_out": int(entry.get("timed_out") or 0),
            "median_ms": entry.get("median_ms"),
        }
    return {"measured": True, "providers": per_provider, "total": board.get("total") or {}}


def scan(cfg: dict[str, Any], *, root: str | Path | None = None) -> dict[str, Any]:
    """Every finding and every candidate the checkout implies. Read-only."""
    base = Path(root) if root else config_mod.REPO_ROOT
    planned = planned_markers(base)
    untested = untested_modules(base)
    requirements = missing_requirements(base)
    gate = verification_summary(cfg)
    autonomy = autonomy_summary(cfg)
    providers = offload_summary(cfg)

    candidates: list[dict[str, Any]] = []

    # 1. Cheap, safe, and genuinely useful: a dedicated test file per module.
    weights = {
        "config": 4.0,
        "orders": 4.0,
        "margins": 4.0,
        "inventory": 3.0,
        "geometry": 3.0,
        "embed": 3.0,
        "experiments": 3.0,
        "needs_owner": 3.0,
        "quotes": 3.0,
        "exports": 2.0,
        "sheets": 2.0,
        "cli": 2.0,
    }
    for ext in plugin_api.active().site_extensions.values():
        if ext.gap_weights:
            weights.update(ext.gap_weights)
    for module in untested:
        impact = weights.get(module, 1.5)
        candidates.append(
            _candidate(
                item_id=f"GAP-TESTS-{_slug(module)}",
                title=f"Add a dedicated test file for faraday_ops/{module}.py",
                why=(
                    f"{module}.py has no tests/test_{module}.py, so its behaviour is "
                    "only covered incidentally by other suites."
                ),
                evidence=f"tests/test_{module}.py is absent",
                files=[f"tests/test_{module}.py"],
                acceptance=[
                    ["python", "-m", "pytest", "-q", f"tests/test_{module}.py"],
                ],
                impact=impact,
                confidence=4.0,
                risk=1.0,
            )
        )

    # 2. Roster entries whose module is still only a design target.
    for requirement in requirements:
        candidates.append(
            _candidate(
                item_id=f"GAP-ROSTER-{_slug(requirement['agent'])}",
                title=f"Build the module {requirement['agent']} requires",
                why=(
                    f"agents.yaml declares {requirement['path']} for "
                    f"{requirement['agent']}, and the file does not exist."
                ),
                evidence=f"{requirement['path']} is missing",
                files=[requirement["path"]],
                acceptance=[],
                impact=4.0,
                confidence=3.0,
                risk=4.0,
                item_class="plan_only",
                blocked_reason="needs a design decision and usually hardware this node lacks",
            )
        )

    # 3. Gate failures: the gate is frozen to agents, so this is a plan.
    for failure in gate.get("failures") or []:
        candidates.append(
            _candidate(
                item_id=f"GAP-GATE-{_slug(str(failure['language']))}-{_slug(str(failure['model']))}",
                title=f"Reduce {failure['language']} gate failures",
                why=(
                    f"{failure['count']} failed verification row(s) for "
                    f"{failure['language'] or 'untagged'} on {failure['model'] or 'an unnamed model'}."
                ),
                evidence="knowledge.db verification_logs",
                files=["mcp_servers/verifier_gate.py"],
                acceptance=[],
                impact=4.0,
                confidence=2.0,
                risk=4.0,
                item_class="plan_only",
                blocked_reason="the verification gate is frozen; a human owns its changes",
            )
        )

    # 4. Repeated worker errors.
    for action, count in (autonomy.get("errors") or {}).items():
        if count < 1:
            continue
        candidates.append(
            _candidate(
                item_id=f"GAP-AUTONOMY-{_slug(action)}",
                title=f"Fix the worker action that keeps failing: {action}",
                why=f"{count} autonomy journal line(s) recorded ok=false for {action}.",
                evidence="autonomy.jsonl",
                files=["faraday_ops/work_queue.py"],
                acceptance=[],
                impact=3.0,
                confidence=2.0,
                risk=3.0,
                item_class="plan_only",
                blocked_reason="needs a diagnosis before a patch is safe",
            )
        )

    # 5. Providers that keep timing out or blocking.
    for name, entry in (providers.get("providers") or {}).items():
        bad = int(entry.get("blocked") or 0) + int(entry.get("timed_out") or 0)
        if bad < 2:
            continue
        candidates.append(
            _candidate(
                item_id=f"GAP-OFFLOAD-{_slug(name)}",
                title=f"Repair the {name} handoff",
                why=(
                    f"{bad} of {entry.get('runs')} recent {name} runs blocked or timed out; "
                    "the shift is spending quota for no reply."
                ),
                evidence="logs/offload transcripts",
                files=["config/config.yaml"],
                acceptance=[],
                impact=3.0,
                confidence=3.0,
                risk=3.0,
                item_class="plan_only",
                blocked_reason="provider entries are owner policy in config/config.yaml",
            )
        )

    # 6. Planned markers are status claims, not work items an agent may close.
    grouped: Counter[str] = Counter()
    for marker in planned:
        grouped[marker["doc"]] += 1
    for doc, count in sorted(grouped.items()):
        candidates.append(
            _candidate(
                item_id=f"GAP-PLANNED-{_slug(doc)}",
                title=f"Decide what to do with the {count} [planned] item(s) in {doc}",
                why=(
                    f"{doc} still marks {count} capability as a design target; "
                    "someone has to choose build, defer or delete."
                ),
                evidence=f"{doc}: " + "; ".join(
                    f"line {item['line']}" for item in planned if item["doc"] == doc
                )[:300],
                files=[],
                acceptance=[],
                impact=3.0,
                confidence=5.0,
                risk=1.0,
                item_class="plan_only",
                blocked_reason="a status claim is an owner decision, not a patch",
            )
        )

    candidates.sort(key=lambda item: (-item["score"], item["id"]))
    return {
        "ok": True,
        "generated_at": datetime.now(UTC).isoformat(),
        "root": str(base),
        "counts": {
            "planned_markers": len(planned),
            "untested_modules": len(untested),
            "missing_requirements": len(requirements),
            "gate_rows": gate.get("rows") if gate.get("measured") else None,
            "autonomy_errors": sum((autonomy.get("errors") or {}).values()),
            "autonomy_refusals": sum((autonomy.get("refusals") or {}).values()),
            "autonomy_pre_fix": int((autonomy.get("pre_fix") or {}).get("count") or 0),
            "autonomy_unattributed": int(
                (autonomy.get("unattributed") or {}).get("count") or 0
            ),
            "candidates": len(candidates),
        },
        "findings": {
            "planned": planned[:MAX_PLANNED_EVIDENCE],
            "untested_modules": untested,
            "missing_requirements": requirements,
            "verification": gate,
            "autonomy": autonomy,
            "offload": providers,
        },
        "candidates": candidates,
    }


def render_backlog(scan_payload: dict[str, Any]) -> str:
    """The human-readable BACKLOG.md the owner reads in the morning."""
    lines = [
        "# Self-build backlog",
        "",
        f"Generated {scan_payload['generated_at']} from `{scan_payload['root']}`.",
        "Every row cites the evidence it came from. `plan_only` rows are not handed",
        "to an agent: they need a decision, hardware or a credential.",
        "",
        "| id | score | class | title | evidence |",
        "|---|---|---|---|---|",
    ]
    for item in scan_payload["candidates"]:
        evidence = str(item["evidence"]).replace("|", "/")[:80]
        lines.append(
            f"| `{item['id']}` | {item['score']} | {item['class']} | "
            f"{item['title']} | {evidence} |"
        )
    if not scan_payload["candidates"]:
        lines.append("| - | - | - | nothing measured | - |")
    lines.append("")
    return "\n".join(lines)
