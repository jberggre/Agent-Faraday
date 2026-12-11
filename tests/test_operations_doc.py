"""The operations doc must exist, be honest about status, and name real commands."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "docs" / "OPERATIONS.md"
README = ROOT / "README.md"


def _sections(text: str) -> list[tuple[str, list[str]]]:
    """Split a markdown file into (heading, body lines) per `## ` heading."""
    out: list[tuple[str, list[str]]] = []
    heading: str | None = None
    body: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if heading is not None:
                out.append((heading, body))
            heading = line[3:].strip()
            body = []
        elif heading is not None:
            body.append(line)
    if heading is not None:
        out.append((heading, body))
    return out


def test_every_section_has_a_status() -> None:
    text = OPS.read_text(encoding="utf-8")
    sections = _sections(text)
    assert sections, "docs/OPERATIONS.md has no `## ` sections"
    for heading, body in sections:
        if heading == "Not built yet":
            continue
        status_lines = [line for line in body if line.startswith("Status:")]
        assert len(status_lines) == 1, f"section {heading!r} has {len(status_lines)} Status: lines"
        line = status_lines[0]
        assert any(word in line for word in ("unit-tested", "measured", "not run")), (
            f"section {heading!r} Status line lacks a measured status word: {line!r}"
        )


def test_every_command_named_exists() -> None:
    text = OPS.read_text(encoding="utf-8")
    headings = [heading for heading, _ in _sections(text)]
    commands = []
    for heading in headings:
        match = re.match(r"`faraday (\S+)`", heading)
        if match:
            commands.append(match.group(1))
    assert len(commands) >= 8, f"expected at least 8 `## `faraday X`` headings, found {len(commands)}"
    for command in commands:
        result = subprocess.run(
            [sys.executable, "-m", "faraday_ops", command, "--help"],
            capture_output=True,
            timeout=60,
            cwd=str(ROOT),
        )
        assert result.returncode == 0, f"`faraday {command} --help` exited {result.returncode}"


def test_planned_items_are_labelled() -> None:
    text = OPS.read_text(encoding="utf-8")
    sections = dict(_sections(text))
    assert "Not built yet" in sections, "docs/OPERATIONS.md has no `## Not built yet` section"
    bullets = [line for line in sections["Not built yet"] if line.strip().startswith("- ")]
    assert len(bullets) >= 4, f"expected at least 4 bullets, found {len(bullets)}"
    for bullet in bullets:
        assert "[planned]" in bullet, f"bullet is not labelled [planned]: {bullet!r}"


def test_readme_links_the_operations_doc() -> None:
    text = README.read_text(encoding="utf-8")
    assert "(docs/OPERATIONS.md)" in text, "README.md does not link to docs/OPERATIONS.md"


def test_readme_names_the_get_started_guide() -> None:
    text = README.read_text(encoding="utf-8")
    assert "Get started checklist" not in text, "README.md still says 'Get started checklist'"
    assert "Get started guide" in text, "README.md does not say 'Get started guide'"