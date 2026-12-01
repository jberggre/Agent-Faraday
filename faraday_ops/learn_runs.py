"""Learn how the owner talks to Faraday from Faraday's own run history.

Local only and deterministic: no model reads the history and no prompt text is
kept. The history is reduced to counts (how short the owner's prompts are, how
often a follow-up corrected the last result, which approval kinds they denied)
and each count becomes one plain fact with its evidence in the sentence. The
facts go through the same review, ``learned.json`` and ``--forget`` path as
every other learned fact, under the source name ``faraday-runs``.
"""

from __future__ import annotations

import re
import sqlite3
import statistics
from pathlib import Path

from .learn_clean import Fact

SOURCE = "faraday-runs"
MIN_PROMPTS = 5  # fewer owner prompts than this is anecdote, not a pattern
MIN_CORRECTIONS = 3
MIN_DENIALS = 2
SHORT_MEDIAN_WORDS = 25
MAX_OWNER_PROMPT_CHARS = 2000  # campaign and brief templates are far longer

_CORRECTION = re.compile(
    r"^\s*(no\b|nope\b|actually\b|wrong\b|that'?s not\b|that is not\b|not what\b|"
    r"still\b|undo\b|revert\b|instead\b|you missed\b)",
    re.IGNORECASE,
)
_KIND = re.compile(r"^[a-z_]{1,24}$")


def _owner_runs(con: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = con.execute(
        "SELECT session_id, prompt FROM runs ORDER BY session_id, created_at"
    ).fetchall()
    keep = []
    for session, prompt in rows:
        text = (prompt or "").strip()
        if not text or len(text) > MAX_OWNER_PROMPT_CHARS or text.startswith("#"):
            continue  # written by a machine (a campaign or brief template), not the owner
        keep.append((session or "", text))
    return keep


def _corrections(owner: list[tuple[str, str]]) -> tuple[int, int]:
    """(prompts that corrected an earlier run in their session, follow-up prompts)."""
    seen: dict[str, int] = {}
    corrected = followups = 0
    for session, text in owner:
        if seen.get(session, 0) > 0:
            followups += 1
            if _CORRECTION.match(text):
                corrected += 1
        seen[session] = seen.get(session, 0) + 1
    return corrected, followups


def propose(db_path: Path) -> list[Fact]:
    """Candidate facts from the run history at *db_path*; empty when evidence is thin."""
    db_path = Path(db_path)
    if not db_path.is_file():
        return []
    try:
        con = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    try:
        owner = _owner_runs(con)
        denied = con.execute(
            "SELECT kind, COUNT(*) FROM approvals WHERE status = 'denied' GROUP BY kind"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()

    facts: list[Fact] = []
    if len(owner) >= MIN_PROMPTS:
        median = int(statistics.median(len(text.split()) for _, text in owner))
        if median <= SHORT_MEDIAN_WORDS:
            facts.append(Fact(
                text=(
                    f"Owner prompts are short (median {median} words across {len(owner)} runs): "
                    "infer unstated details from the workspace before asking."
                ),
                category="style",
                sources=(SOURCE,),
            ))
        corrected, followups = _corrections(owner)
        if corrected >= MIN_CORRECTIONS:
            facts.append(Fact(
                text=(
                    f"Owner corrected the previous result in {corrected} of {followups} follow-up "
                    "prompts: re-read the request and check each named file before saying done."
                ),
                category="workflow",
                sources=(SOURCE,),
            ))
    for kind, count in sorted(denied):
        if count >= MIN_DENIALS and _KIND.match(str(kind)):
            facts.append(Fact(
                text=f"Owner denied {count} {kind} requests: ask before attempting a {kind} action.",
                category="avoid",
                sources=(SOURCE,),
            ))
    return facts
