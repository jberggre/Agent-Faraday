"""The landing page has to fit a phone without hiding a card under the composer.

Two things were measured at 432x788, the browser this checkout drives: the two-column
starter grid ran from 203 to 583 while the composer started at 543, so the fourth card was
painted underneath it and the page could not scroll (scrollHeight == innerHeight). The rule
that stacks the grid on a narrow screen lives inside a media query in a separate
stylesheet, so a plain grep for the selector is not enough: this module walks @media blocks
in app.css and the files it imports, and only checks declarations a phone actually gets.
"""
from __future__ import annotations

import re
from pathlib import Path

from faraday_ops.workbench import host

_ROOT = Path(host.APP_ROOT)
_ENTRY = _ROOT / "app.css"
_IMPORT = re.compile(r"@import\s+(?:url\()?[\"']([^\"']+)[\"']")


def _imports() -> list[str]:
    return _IMPORT.findall(_ENTRY.read_text())


def _imported_files() -> list[Path]:
    return [(_ENTRY.parent / target).resolve() for target in _imports()]


def test_the_entry_imports_its_partials() -> None:
    """A browser asked for /faraday/assets/app.css once found no rules in it at all."""
    assert _imports(), "app.css stopped importing its partials"


def test_every_import_is_a_file_the_host_can_serve() -> None:
    """One missing partial costs the page its whole layout, so check them all."""
    for served in _imported_files():
        assert served.is_file(), served
        assert host.STATIC_TYPES.get(served.suffix.lower()) == "text/css; charset=utf-8"


_STACKS = re.compile(r"grid-template-columns:\s*(?:minmax\(0,\s*1fr\)|1fr)")
_BLOCK = re.compile(r"@media([^{]*)\{((?:[^{}]|\{[^{}]*\})*)\}")


def _rules_inside_media(files: list[Path], selector: str) -> list[str]:
    """Every declaration for *selector* that only a narrow screen receives."""
    found = []
    for path in files:
        for media in _BLOCK.finditer(path.read_text()):
            for rule in re.finditer(selector + r"\s*\{([^{}]*)\}", media.group(2)):
                found.append(rule.group(1))
    return found


def test_a_narrow_screen_stacks_the_starter_grid() -> None:
    """On a phone the two-column grid costs more height than the page has."""
    declared = _rules_inside_media(_imported_files(), r"[^{}]*\.fa-starter-grid")
    assert declared, "no media query styles the starter grid"
    assert any(_STACKS.search(rules) for rules in declared), "the grid keeps two columns on a phone"
