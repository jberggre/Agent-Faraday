#!/usr/bin/env python3
"""Check that a review report's findings cite real code.

Usage: check_review.py REPORT [--root DIR]

Exit codes:
  0 — every finding verifies
  1 — any finding is unverified, or there are no findings
  2 — REPORT does not exist
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops.citations import parse_findings, problems


def main(argv: list[str]) -> int:
    if not argv:
        print("Usage: check_review.py REPORT [--root DIR]", file=sys.stderr)
        return 2

    report_path = Path(argv[0])
    root = Path.cwd()
    if "--root" in argv:
        idx = argv.index("--root")
        if idx + 1 < len(argv):
            root = Path(argv[idx + 1])

    if not report_path.is_file():
        print(f"Report not found: {report_path}", file=sys.stderr)
        return 2

    text = report_path.read_text(encoding="utf-8")
    findings = parse_findings(text)

    if not findings:
        print("No findings found in the report.", file=sys.stderr)
        return 1

    verified_count = 0
    for f in findings:
        probs = problems(f, root)
        if probs:
            print(f"UNVERIFIED F{f.n} {f.path}:{f.line}: {probs[0]}")
        else:
            print(f"ok F{f.n} {f.path}:{f.line}")
            verified_count += 1

    total = len(findings)
    print(f"verified {verified_count} of {total} findings")
    return 0 if verified_count == total else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))