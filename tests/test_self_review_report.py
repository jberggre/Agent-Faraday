"""Checks that self-review/REPORT.md backs every finding with code that is really there.

The report is optional: with no report the tests skip. When it exists, each finding must
quote the cited line exactly, name only identifiers the cited file contains, and a
"measured" finding must show the command it ran and that command's output.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "self-review" / "REPORT.md"
HEADING = re.compile(
    r"^### F(\d+) — (.+) · ([\w./-]+):(\d+) · (S|M|L) · (measured|read)\s*$", re.M
)
MIN_FINDINGS = 20
MIN_MEASURED = 5

pytestmark = pytest.mark.skipif(not REPORT.is_file(), reason="no self-review report")


def _findings() -> list[dict]:
    text = REPORT.read_text(encoding="utf-8")
    heads = list(HEADING.finditer(text))
    out = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        section = text.find("\n## ", m.end(), end)
        if section != -1:
            end = section
        out.append(
            {
                "n": m.group(1),
                "title": m.group(2),
                "path": m.group(3),
                "line": int(m.group(4)),
                "kind": m.group(6),
                "body": text[m.end():end],
            }
        )
    return out


def _block(body: str, label: str) -> str | None:
    m = re.search(rf"^{label}\s*\n```[^\n]*\n(.*?)\n```", body, re.M | re.S)
    return m.group(1) if m else None


def test_report_has_enough_findings_and_measurements() -> None:
    found = _findings()
    assert len(found) >= MIN_FINDINGS, f"{len(found)} findings, need {MIN_FINDINGS}"
    measured = [f for f in found if f["kind"] == "measured"]
    assert len(measured) >= MIN_MEASURED, f"{len(measured)} measured, need {MIN_MEASURED}"
    text = REPORT.read_text(encoding="utf-8")
    assert re.search(r"^Reviewed at [0-9a-f]{7,40}\s*$", text, re.M)
    assert "\n## What I could not check" in text


def test_every_quote_is_the_cited_line() -> None:
    bad = []
    for f in _findings():
        src = ROOT / f["path"]
        if not src.is_file():
            bad.append(f"F{f['n']}: {f['path']} does not exist")
            continue
        lines = src.read_text(encoding="utf-8", errors="replace").splitlines()
        quote = _block(f["body"], "Quote:")
        if not quote or not quote.strip():
            bad.append(f"F{f['n']}: no Quote: block")
            continue
        qlines = [q.strip() for q in quote.splitlines() if q.strip()]
        start = f["line"] - 1
        if not 0 <= start < len(lines) or lines[start].strip() != qlines[0]:
            bad.append(f"F{f['n']}: first quoted line is not {f['path']}:{f['line']}")
            continue
        window = [x.strip() for x in lines[start:start + 40]]
        missing = [q for q in qlines if q not in window]
        if missing:
            bad.append(f"F{f['n']}: quoted lines not near {f['path']}:{f['line']}: {missing[:2]}")
    assert not bad, "\n".join(bad)


def test_named_code_exists_in_the_cited_file() -> None:
    bad = []
    for f in _findings():
        src = ROOT / f["path"]
        if not src.is_file():
            continue
        content = src.read_text(encoding="utf-8", errors="replace")
        for name in re.findall(r"`([A-Za-z_][\w.]*)(?:\(\))?`", f["title"]):
            last = name.split(".")[-1]
            if "/" in name or last.endswith(("py", "md", "js", "json", "sh", "toml")):
                continue
            if last not in content:
                bad.append(f"F{f['n']}: `{name}` is not in {f['path']}")
    assert not bad, "\n".join(bad)


def test_measured_findings_show_command_and_output() -> None:
    bad = []
    for f in _findings():
        if f["kind"] != "measured":
            continue
        if not _block(f["body"], "Command:"):
            bad.append(f"F{f['n']}: measured but no Command: block")
        out = _block(f["body"], "Output:")
        if not out or not out.strip():
            bad.append(f"F{f['n']}: measured but no Output: block")
    assert not bad, "\n".join(bad)
