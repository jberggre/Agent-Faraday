"""Truth tests for the quick-start docs and bootstrap script.

These tests read repository files only (no writes), so they are hermetic and
pass twice in a row.
"""
from __future__ import annotations

from tests.conftest import repo_config_file

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _bash_blocks(text: str) -> list[list[str]]:
    """Return every ```bash block in *text* as a list of lines."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if current is None:
            if stripped == "```bash":
                current = []
        else:
            if stripped == "```":
                blocks.append(current)
                current = None
            else:
                current.append(line)
    return blocks


def _command_of(line: str) -> str:
    """The text before any `#` comment, stripped."""
    return line.split("#", 1)[0].strip()


def test_quickstart_never_calls_a_preview_an_install() -> None:
    text = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    for block in _bash_blocks(text):
        for line in block:
            cmd = _command_of(line)
            if not cmd.startswith("./install.sh"):
                continue
            # Every invocation must be explicit about what it does.
            assert "--dry-run" in cmd or "--yes" in cmd, (
                f"bare ./install.sh in docs/QUICKSTART.md: {line!r}"
            )
            # A bare ./install.sh must not be described with the word "install"
            # unless the command has --yes.
            if "--yes" not in cmd:
                comment = line.split("#", 1)[1] if "#" in line else ""
                assert "install" not in comment.lower(), (
                    f"bare ./install.sh described as install: {line!r}"
                )


def test_quickstart_does_not_offer_requirements_as_an_install() -> None:
    text = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    assert "pip install -r requirements.txt" not in text


def test_readme_bare_faraday_matches_the_config_default() -> None:
    cfg = yaml.safe_load(repo_config_file(ROOT).read_text(encoding="utf-8"))
    assert cfg["ui"]["default"] == "app"

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = _bash_blocks(readme)
    assert blocks, "README.md has no bash block"
    first_block = blocks[0]

    bare_lines = [line for line in first_block if _command_of(line) == "faraday"]
    assert bare_lines, "README first bash block has no bare `faraday` line"
    for line in bare_lines:
        comment = line.split("#", 1)[1] if "#" in line else ""
        assert "App" in comment, f"bare faraday comment missing 'App': {line!r}"
        assert "terminal console" not in comment, (
            f"bare faraday comment says 'terminal console': {line!r}"
        )


def test_readme_quick_start_runs_init() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = _bash_blocks(readme)
    assert blocks, "README.md has no bash block"
    first_block = blocks[0]

    commands = [_command_of(line) for line in first_block]
    assert "./bootstrap.sh" in commands, "README first bash block has no ./bootstrap.sh"
    assert "faraday init" in commands, "README first bash block has no `faraday init`"
    assert "faraday" in commands, "README first bash block has no bare `faraday`"

    bootstrap_idx = commands.index("./bootstrap.sh")
    init_idx = commands.index("faraday init")
    bare_idx = commands.index("faraday")

    assert bootstrap_idx < init_idx < bare_idx, (
        f"expected order bootstrap.sh < faraday init < faraday, "
        f"got indices {bootstrap_idx}, {init_idx}, {bare_idx}"
    )


def test_bootstrap_points_to_init() -> None:
    text = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
    assert "faraday init" in text