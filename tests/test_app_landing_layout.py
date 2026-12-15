"""On a phone the landing has to show every starter card and the composer.

Measured at 432x788, the browser this checkout drives: the landing is one scroll container
whose only child centres itself and overflows in both directions. The fourth starter card
was painted underneath the composer (the hero ended at 543 and the composer began at 543)
and the column could not scroll (scrollHeight == clientHeight). Two narrow-screen rules fix
that, and they have to name the landing so a nested composer keeps its own layout.
"""
from __future__ import annotations

import re
from pathlib import Path

from faraday_ops.workbench import host

_ROOT = Path(host.APP_ROOT)
_ENTRY = _ROOT / "app.css"
_IMPORT = re.compile(r"@import\s+(?:url\()?[\"']([^\"']+)[\"']")
_BLOCK = re.compile(r"@media([^{]*)\{((?:[^{}]|\{[^{}]*\})*)\}")
_STACKS = re.compile(r"grid-template-columns:\s*(?:minmax\(0,\s*1fr\)|1fr)")


def _imported_files() -> list[Path]:
    """app.css and every file it imports, resolved the way a browser would."""
    return [(_ENTRY.parent / target).resolve() for target in _IMPORT.findall(_ENTRY.read_text())]


def _narrow_screen_rules(files: list[Path], needle: str) -> list[str]:
    """Every rule inside a @media block whose text mentions *needle*."""
    found = []
    for path in files:
        for media in _BLOCK.finditer(path.read_text()):
            for rule in re.finditer(r"([^{}]+)\{([^{}]*)\}", media.group(2)):
                if needle in rule.group(1):
                    found.append(rule.group(1).strip() + " { " + rule.group(2).strip() + " }")
    return found


def test_a_narrow_screen_stacks_the_starter_grid() -> None:
    """Two columns of cards cost more height than the first screenful has."""
    rules = _narrow_screen_rules(_imported_files(), ".fa-starter-grid")
    assert rules, "no media query styles the starter grid"
    assert any(_STACKS.search(rule) for rule in rules), rules


def test_the_narrow_screen_rules_do_not_need_an_ancestor() -> None:
    """The browser this checkout drives applies a class rule to the element itself only once that one
    element carries the class: `.fa-app-chat.is-empty-home .fa-starter-grid` never applied to a grid
    under a `.fa-app-chat.is-empty-home` chat, while the same rule with `.fa-starter-grid` alone did.
    Two classes in one selector resolve here, two levels of them do not. Landing-only rules would
    read better and would not reach a conversation, so this is worth retrying on a real browser.
    """
    for rule in _narrow_screen_rules(_imported_files(), ".fa-starter-grid") + _narrow_screen_rules(
        _imported_files(), ".fa-starter-card"
    ):
        assert ".is-empty-home" not in rule, rule
