#!/usr/bin/env python3
"""Measure plan runs from their PLAN-RESULTS.md files.

    python tools/plan_report.py PLAN-RESULTS.md [PLAN-RESULTS.md ...] [--json]

Every plan run appends one line per step to PLAN-RESULTS.md; this reads those
lines back into numbers. Each line is `- <STEP> <title>: <outcome>`, where STEP
is letters and digits (W12, S2b, O1) and the outcome is one of:

  ok after 1 try, commit abc1234
  ok after 2 tries, no changes
  failed after 3 tries (last exit 1)
  failed after 3 tries (gates: red=stale-or-hollow, scope=out-of-scope)
  stopped, <reason>
  conflict, <reason>: <detail>
  failed, <reason>: <detail>

Any other line, including blank lines and headings, is ignored.

Exit code is 0 on success, 2 when no file can be read.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# The five outcome prefixes that mark a line as a step result.
_OUTCOME_PREFIXES = ("ok after ", "failed after ", "stopped, ", "conflict, ", "failed, ")

# A step id: letters and digits (W12, S2b, O1).
_STEP_RE = re.compile(r"^[A-Za-z0-9]+$")

# The commit hash: 7 to 40 hex characters after "commit ".
_COMMIT_RE = re.compile(r"commit ([0-9a-fA-F]{7,40})")

# The gate failure names inside "(gates: ...)".
_GATE_NAMES_RE = re.compile(r"\(gates:\s*([^)]+)\)")

# The rescue note: "the run ended with exit".
_RESCUE_RE = re.compile(r"the run ended with exit")


def parse_line(line: str) -> dict | None:
    """Parse one PLAN-RESULTS.md line into a dict, or None if it is not a step result.

    Returns a dict with keys: step, title, outcome, tries, commit, no_changes,
    gated, failed_gates, rescued, reason.
    """
    stripped = line.strip()
    if not stripped.startswith("- "):
        return None

    # Find the last ": " that is followed by one of the outcome prefixes.
    # This handles titles that contain colons.
    best_pos = -1
    search_from = 0
    while True:
        pos = stripped.find(": ", search_from)
        if pos == -1:
            break
        after = stripped[pos + 2:]
        if any(after.startswith(prefix) for prefix in _OUTCOME_PREFIXES):
            best_pos = pos
            search_from = pos + 2
        else:
            search_from = pos + 2

    if best_pos == -1:
        return None

    # Split into step+title and outcome.
    head = stripped[2:best_pos]  # after "- " and before the last ": "
    outcome_text = stripped[best_pos + 2:]

    # Split head into step and title.
    parts = head.split(None, 1)
    if not parts:
        return None
    step = parts[0]
    if not _STEP_RE.match(step):
        return None
    title = parts[1] if len(parts) > 1 else ""

    # Parse the outcome.
    outcome = ""
    tries: int | None = None
    commit: str | None = None
    no_changes = False
    gated = False
    failed_gates: list[str] = []
    rescued = False
    reason = ""

    if outcome_text.startswith("ok after "):
        outcome = "ok"
        # "ok after 1 try, commit abc1234" or "ok after 2 tries, no changes"
        # Optionally followed by " (committed during the run)", then optionally
        # "; <gate summary>", then optionally "; the run ended with exit 1 but ..."
        rest = outcome_text[len("ok after "):]
        # Extract tries: "1 try" or "2 tries". The pattern is written without
        # escapes so no shell or editor can mangle it: the optional "ies" is a
        # literal alternation, not a quantifier on "s".
        tries_match = re.match(r"([0-9]+)\s+(?:try|tries)\b", rest)
        if tries_match:
            tries = int(tries_match.group(1))
        # Extract commit.
        commit_match = _COMMIT_RE.search(rest)
        if commit_match:
            commit = commit_match.group(1)
        # Check for "no changes".
        if "no changes" in rest:
            no_changes = True
        # Check for gate summary: "; <gate summary>"
        if "; " in rest:
            # The gate summary is between the first "; " and the next "; " or end.
            parts_after = rest.split("; ", 1)
            if len(parts_after) > 1:
                gate_text = parts_after[1]
                # Check if there is another "; " (the rescue note).
                if "; " in gate_text:
                    gate_text = gate_text.split("; ", 1)[0]
                # The gate summary is non-empty and not the rescue note.
                if gate_text and not _RESCUE_RE.match(gate_text):
                    gated = True
        # Check for rescue note.
        if _RESCUE_RE.search(rest):
            rescued = True

    elif outcome_text.startswith("failed after "):
        outcome = "failed"
        # "failed after 3 tries (last exit 1)" or "failed after 3 tries (gates: ...)"
        rest = outcome_text[len("failed after "):]
        tries_match = re.match(r"([0-9]+)\s+(?:try|tries)\b", rest)
        if tries_match:
            tries = int(tries_match.group(1))
        # Check for gate failures.
        gate_match = _GATE_NAMES_RE.search(rest)
        if gate_match:
            gated = True
            gate_text = gate_match.group(1)
            # Extract names before "=" inside "(gates: ...)".
            for part in gate_text.split(", "):
                if "=" in part:
                    name = part.split("=", 1)[0].strip()
                    if name:
                        failed_gates.append(name)

    elif outcome_text.startswith("stopped, "):
        outcome = "stopped"
        reason = outcome_text[len("stopped, "):]

    elif outcome_text.startswith("conflict, "):
        outcome = "conflict"
        # "conflict, <reason>: <detail>"
        reason = outcome_text[len("conflict, "):]

    elif outcome_text.startswith("failed, "):
        outcome = "failed"
        # "failed, <reason>: <detail>"
        reason = outcome_text[len("failed, "):]

    return {
        "step": step,
        "title": title,
        "outcome": outcome,
        "tries": tries,
        "commit": commit,
        "no_changes": no_changes,
        "gated": gated,
        "failed_gates": failed_gates,
        "rescued": rescued,
        "reason": reason,
    }


def read(path: Path) -> list[dict]:
    """Read one PLAN-RESULTS.md file and return the parsed results, in order.

    Each result has an added key "plan" (the name of the file's parent folder).
    """
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    plan_name = path.parent.name
    results: list[dict] = []
    for line in text.splitlines():
        parsed = parse_line(line)
        if parsed is not None:
            parsed["plan"] = plan_name
            results.append(parsed)
    return results


def summarise(results: list[dict]) -> dict:
    """Summarise a list of parsed results.

    When a step appears more than once in the same plan folder, only its last
    line counts. Returns a dict with keys: steps, lines, ok, ok_first_try,
    ok_after_retry, no_changes, failed, stopped, conflict, rescued, gated,
    failed_gates.
    """
    # Group by (plan, step) and keep only the last line for each.
    last_by_key: dict[tuple[str, str], dict] = {}
    for row in results:
        key = (row.get("plan", ""), row["step"])
        last_by_key[key] = row

    counted = list(last_by_key.values())

    steps = len(counted)
    lines = len(results)
    ok = sum(1 for r in counted if r["outcome"] == "ok")
    ok_first_try = sum(1 for r in counted if r["outcome"] == "ok" and r["tries"] == 1)
    ok_after_retry = sum(1 for r in counted if r["outcome"] == "ok" and r["tries"] is not None and r["tries"] > 1)
    no_changes = sum(1 for r in counted if r["no_changes"])
    failed = sum(1 for r in counted if r["outcome"] == "failed")
    stopped = sum(1 for r in counted if r["outcome"] == "stopped")
    conflict = sum(1 for r in counted if r["outcome"] == "conflict")
    rescued = sum(1 for r in counted if r["rescued"])
    gated = sum(1 for r in counted if r["gated"])

    # failed_gates: a dict from gate name to count, over counted steps.
    failed_gates: dict[str, int] = {}
    for r in counted:
        for name in r["failed_gates"]:
            failed_gates[name] = failed_gates.get(name, 0) + 1

    return {
        "steps": steps,
        "lines": lines,
        "ok": ok,
        "ok_first_try": ok_first_try,
        "ok_after_retry": ok_after_retry,
        "no_changes": no_changes,
        "failed": failed,
        "stopped": stopped,
        "conflict": conflict,
        "rescued": rescued,
        "gated": gated,
        "failed_gates": failed_gates,
    }


def main(argv: list[str]) -> int:
    """Print a summary of the given PLAN-RESULTS.md files.

    Arguments are PLAN-RESULTS.md files, plus an optional --json that prints
    json.dumps(summarise(...), indent=2, sort_keys=True). Without --json, print
    one "name: value" line per key in this order: steps, lines, ok,
    ok_first_try, ok_after_retry, no_changes, failed, stopped, conflict,
    rescued, gated, then "failed_gates: name=count, ..." sorted by name.

    Return 2 and print a message to stderr when no file can be read; otherwise
    return 0.
    """
    if not argv:
        print("Usage: plan_report.py PLAN-RESULTS.md [PLAN-RESULTS.md ...] [--json]", file=sys.stderr)
        return 2

    as_json = "--json" in argv
    paths = [Path(a) for a in argv if a != "--json"]

    if not paths:
        print("No files given.", file=sys.stderr)
        return 2

    all_results: list[dict] = []
    any_read = False
    for path in paths:
        results = read(path)
        if results:
            any_read = True
        all_results.extend(results)

    if not any_read:
        print("No file could be read.", file=sys.stderr)
        return 2

    summary = summarise(all_results)

    if as_json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        # Print in the specified order.
        order = [
            "steps", "lines", "ok", "ok_first_try", "ok_after_retry",
            "no_changes", "failed", "stopped", "conflict", "rescued", "gated",
        ]
        for key in order:
            print(f"{key}: {summary[key]}")
        # failed_gates: name=count, ... sorted by name.
        fg = summary["failed_gates"]
        if fg:
            parts = [f"{name}={count}" for name, count in sorted(fg.items())]
            print(f"failed_gates: {', '.join(parts)}")
        else:
            print("failed_gates: ")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
