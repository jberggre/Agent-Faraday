"""Verify that a review report's findings cite real code.

A finding heading looks like:
    ### F1 — title · path/to/file.py:42 · S · measured

The body may contain fenced blocks labelled Quote:, Command:, and Output:.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

HEADING = re.compile(
    r"^### F(\d+) — (.+) · ([\w./-]+):(\d+) · (S|M|L) · (measured|read)\s*$", re.M
)


@dataclass(frozen=True)
class Finding:
    n: str
    title: str
    path: str
    line: int
    kind: str
    body: str


def parse_findings(text: str) -> list[Finding]:
    """Split a report into Finding objects using the same logic as the test."""
    heads = list(HEADING.finditer(text))
    out: list[Finding] = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        section = text.find("\n## ", m.end(), end)
        if section != -1:
            end = section
        out.append(
            Finding(
                n=m.group(1),
                title=m.group(2),
                path=m.group(3),
                line=int(m.group(4)),
                kind=m.group(6),
                body=text[m.end():end],
            )
        )
    return out


def _block(body: str, label: str) -> str | None:
    m = re.search(rf"^{label}\s*\n```[^\n]*\n(.*?)\n```", body, re.M | re.S)
    return m.group(1) if m else None


def problems(finding: Finding, root: Path) -> list[str]:
    """Return a list of problem strings for one finding."""
    bad: list[str] = []
    src = root / finding.path
    if Path(finding.path).is_absolute() or not src.resolve().is_relative_to(root.resolve()):
        return [f"F{finding.n}: {finding.path} is outside the folder"]
    if not src.is_file():
        bad.append(f"F{finding.n}: {finding.path} does not exist")
        return bad

    lines = src.read_text(encoding="utf-8", errors="replace").splitlines()

    # Rule 1: Quote block must match the cited line.
    quote = _block(finding.body, "Quote:")
    if not quote or not quote.strip():
        bad.append(f"F{finding.n}: no Quote: block")
    else:
        qlines = [q.strip() for q in quote.splitlines() if q.strip()]
        start = finding.line - 1
        if not 0 <= start < len(lines) or lines[start].strip() != qlines[0]:
            bad.append(f"F{finding.n}: first quoted line is not {finding.path}:{finding.line}")
        else:
            window = [x.strip() for x in lines[start:start + 40]]
            missing = [q for q in qlines if q not in window]
            if missing:
                bad.append(
                    f"F{finding.n}: quoted lines not near {finding.path}:{finding.line}: {missing[:2]}"
                )

    # Rule 2: backticked names in the title must appear in the cited file.
    content = src.read_text(encoding="utf-8", errors="replace")
    for name in re.findall(r"`([A-Za-z_][\w.]*)(?:\(\))?`", finding.title):
        last = name.split(".")[-1]
        if "/" in name or last.endswith(("py", "md", "js", "json", "sh", "toml")):
            continue
        if last not in content:
            bad.append(f"F{finding.n}: `{name}` is not in {finding.path}")

    # Rule 3: measured findings need Command: and Output: blocks.
    if finding.kind == "measured":
        if not _block(finding.body, "Command:"):
            bad.append(f"F{finding.n}: measured but no Command: block")
        out = _block(finding.body, "Output:")
        if not out or not out.strip():
            bad.append(f"F{finding.n}: measured but no Output: block")

    return bad


def check(text: str, root: Path) -> tuple[list[Finding], list[Finding], list[str]]:
    """Return (verified, unverified, all_problems)."""
    findings = parse_findings(text)
    verified: list[Finding] = []
    unverified: list[Finding] = []
    all_problems: list[str] = []
    for f in findings:
        probs = problems(f, root)
        if probs:
            unverified.append(f)
            all_problems.extend(probs)
        else:
            verified.append(f)
    return verified, unverified, all_problems