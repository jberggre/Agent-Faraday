"""Pure helpers for picking which candidate fix to apply."""
from __future__ import annotations

from .. import config as config_mod
from .trial import TrialResult


def wanted(cfg: dict) -> int:
    """Return improve.candidates clamped to 1..3, defaulting to 1."""
    raw = config_mod.get(cfg, "improve", "candidates", default=1)
    # Reject bool (subclass of int), float, str, None, etc.
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 1
    if raw != int(raw):
        return 1
    return max(1, min(3, raw))


def new_failures(result: TrialResult) -> int:
    """Count checks that did not pass after and were not failing before."""
    count = 0
    for check in result.checks:
        if not check.get("passed_after", False) and not check.get("failed_before", False):
            count += 1
    return count


def size(diff: str) -> int:
    """Count changed lines. File headers are skipped only outside a hunk, so a changed line that looks like one counts."""
    count = 0
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk and line.startswith(("+++", "---")):
            continue
        elif line.startswith(("+", "-")):
            count += 1
    return count


def choose(rows: list[dict]) -> int | None:
    """Pick the best row index: ok=True, new_failures=0, smallest diff."""
    best_idx: int | None = None
    best_size: int | None = None

    for i, row in enumerate(rows):
        if not row["result"].ok:
            continue
        if new_failures(row["result"]) > 0:
            continue
        s = size(row["diff"])
        if best_idx is None or s < best_size:
            best_idx = i
            best_size = s

    return best_idx


def entries(rows: list[dict], best: int | None, wanted: int, notes: dict[int, str]) -> list[dict]:
    """One record for every candidate asked for: what it measured, or why it was never judged."""
    by_number = {row["n"]: (index, row) for index, row in enumerate(rows)}
    found = []
    for number in range(1, wanted + 1):
        if number not in by_number:
            found.append({"n": number, "kept": False, "ok": False, "reason": notes.get(number) or "not started"})
            continue
        index, row = by_number[number]
        result = row["result"]
        found.append({
            "n": number, "kept": index == best, "ok": bool(result.ok), "reason": str(result.reason)[:300],
            "before": result.before, "after": result.after, "files": list(result.files),
            "changed_lines": size(row["diff"]), "new_failures": new_failures(result),
            "seconds": round(float(result.seconds), 3),
        })
    return found
