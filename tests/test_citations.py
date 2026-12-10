"""Tests for faraday_ops/citations.py and tools/check_review.py.

Every test writes only under tmp_path and must pass when run twice in a row.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "check_review.py"

spec = importlib.util.spec_from_file_location("check_review", SCRIPT)
check_review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_review)

from faraday_ops.citations import check, parse_findings  # noqa: E402

SOURCE = """\
def alpha():
    return 1


def beta():
    return 2


def gamma():
    return 3
"""

GOOD_REPORT = """\
### F1 — alpha exists · src/mod.py:1 · S · read

Quote:
```python
def alpha():
```
"""

BAD_QUOTE_REPORT = """\
### F1 — alpha exists · src/mod.py:1 · S · read

Quote:
```python
def nonexistent():
```
"""

BAD_PATH_REPORT = """\
### F1 — alpha exists · src/missing.py:1 · S · read

Quote:
```python
def alpha():
```
"""

BAD_NAME_REPORT = """\
### F1 — `nonexistent_function` exists · src/mod.py:1 · S · read

Quote:
```python
def alpha():
```
"""

MEASURED_NO_OUTPUT_REPORT = """\
### F1 — alpha exists · src/mod.py:1 · S · measured

Quote:
```python
def alpha():
```

Command:
```bash
echo hi
```
"""

TWO_FINDINGS_REPORT = """\
### F1 — alpha exists · src/mod.py:1 · S · read

Quote:
```python
def alpha():
```

### F2 — beta exists · src/mod.py:4 · S · read

Quote:
```python
def nonexistent():
```
"""


def _write_source(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "mod.py").write_text(SOURCE, encoding="utf-8")
    return tmp_path


def test_a_correct_finding_verifies(tmp_path: Path) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(GOOD_REPORT, encoding="utf-8")
    findings, unverified, probs = check(report.read_text(encoding="utf-8"), root)
    assert len(findings) == 1
    assert len(unverified) == 0
    assert probs == []


def test_a_quote_that_is_not_the_cited_line_is_unverified(tmp_path: Path) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(BAD_QUOTE_REPORT, encoding="utf-8")
    findings, unverified, probs = check(report.read_text(encoding="utf-8"), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert any("F1:" in p for p in probs)


def test_a_cited_file_that_does_not_exist_is_unverified(tmp_path: Path) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(BAD_PATH_REPORT, encoding="utf-8")
    findings, unverified, probs = check(report.read_text(encoding="utf-8"), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert any("F1:" in p for p in probs)


def test_a_name_in_the_title_that_is_not_in_the_file_is_unverified(tmp_path: Path) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(BAD_NAME_REPORT, encoding="utf-8")
    findings, unverified, probs = check(report.read_text(encoding="utf-8"), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert any("F1:" in p for p in probs)


def test_a_measured_finding_without_output_is_unverified(tmp_path: Path) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(MEASURED_NO_OUTPUT_REPORT, encoding="utf-8")
    findings, unverified, probs = check(report.read_text(encoding="utf-8"), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert any("F1:" in p for p in probs)


def test_the_body_stops_at_the_next_section(tmp_path: Path) -> None:
    _write_source(tmp_path)
    text = """\
### F1 — alpha exists · src/mod.py:1 · S · read

Quote:
```python
def alpha():
```

## What I could not check

Some text here that should not be part of F1's body.
"""
    findings = parse_findings(text)
    assert len(findings) == 1
    assert "Some text here" not in findings[0].body


def test_the_tool_exits_1_and_names_the_unverified_finding(tmp_path: Path, capsys) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(TWO_FINDINGS_REPORT, encoding="utf-8")
    rc = check_review.main([str(report), "--root", str(root)])
    captured = capsys.readouterr()
    assert rc == 1
    assert "UNVERIFIED F2" in captured.out


def test_the_tool_exits_0_when_every_finding_verifies(tmp_path: Path, capsys) -> None:
    root = _write_source(tmp_path)
    report = tmp_path / "REPORT.md"
    report.write_text(GOOD_REPORT, encoding="utf-8")
    rc = check_review.main([str(report), "--root", str(root)])
    captured = capsys.readouterr()
    assert rc == 0
    assert "verified 1 of 1 findings" in captured.out


def test_the_tool_exits_2_for_a_missing_report(tmp_path: Path) -> None:
    rc = check_review.main([str(tmp_path / "no_such_report.md")])
    assert rc == 2