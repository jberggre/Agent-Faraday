"""Which sections exist on the console, which on the web, and why they differ.

The console and the web workbench are two views of one product. This pins the
current matrix, so a section added to one surface only fails here, by name, and
whoever adds it must either build the other side or write down why not. Gaps
that remain are listed with their reason; closing one means moving its name
into COMMON in the same commit.
"""
from __future__ import annotations

import re
from pathlib import Path

from faraday_ops.tui.app import VIEW_ALIASES, VIEW_LABELS

ROUTER = Path(__file__).resolve().parents[1] / "web" / "workbench" / "router.js"

COMMON = {"home", "automations", "agents", "settings", "logs"}
# Console pages that the web reaches as a route or a panel, not a sidebar section.
CONSOLE_ONLY = {
    "chat": "the web's Chat is a route (#/chat), not a sidebar section",
    "runs": "the web's run inspector is a route (#/runs/<id>)",
    "work": "the web folds work into Home's panels",
    "mcp": "the web shows MCP under Agents (legacy route #/mcp)",
    "plugins": "the web shows plugins under Agents (legacy route #/plugins)",
}
# Web pages with no console counterpart yet: real gaps, not designs.
WEB_ONLY = {
    "website": "the console aliases it to Work: no dedicated site view",
    "network": "the console aliases it to Logs: no dedicated tunnel and VPN view",
    "daemons": "the console aliases it to Logs: no dedicated daemon units view",
    "providers": "the console aliases it to Settings; deliberately empty on the web until a real provider list exists",
    "customize": "the console aliases it to Settings; panel layout is a web-only preference",
    "connectors": "no console view of connectors",
    "autonomy": "no console view of the planning cadence and break",
    "screen": "no console view of the desktop grant",
}


def labels_from(text: str) -> set[str]:
    """The keys of SECTION_LABELS, bare, quoted or hyphenated."""
    block = re.search(r"export const SECTION_LABELS = \{(.*?)\};", text, re.S)
    assert block, "SECTION_LABELS not found in router.js"
    return set(re.findall(r"""^\s*["']?([\w-]+)["']?\s*:""", block.group(1), re.M))


def _web_sections() -> set[str]:
    return labels_from(ROUTER.read_text(encoding="utf-8"))


def _console_sections() -> set[str]:
    # Every view the console can open, plus Home (the chat view's empty state);
    # the editor is a tool, not a section.
    return ({"home"} | set(VIEW_LABELS)) - {"editor"}


def test_the_pinned_matrix_matches_both_surfaces() -> None:
    web, console = _web_sections(), _console_sections()
    assert web & console == COMMON
    assert console - web == set(CONSOLE_ONLY)
    assert web - console == set(WEB_ONLY)


def test_every_difference_has_a_written_reason() -> None:
    assert all(reason.strip() for reason in {**CONSOLE_ONLY, **WEB_ONLY}.values())
    assert not (COMMON & set(CONSOLE_ONLY)) and not (COMMON & set(WEB_ONLY))


def test_the_key_parser_sees_quoted_and_hyphenated_keys() -> None:
    sample = 'export const SECTION_LABELS = {\n  home: "Home",\n  "dev-tools": "Dev",\n  \'x\': "X",\n};'
    assert labels_from(sample) == {"home", "dev-tools", "x"}


def test_a_console_view_added_without_a_sidebar_entry_is_still_counted(monkeypatch) -> None:
    from faraday_ops.tui import app

    monkeypatch.setitem(app.VIEW_LABELS, "newview", "New")
    assert "newview" in _console_sections()


def test_aliases_are_not_called_missing_views() -> None:
    # The console sends these to another view; the matrix must say so.
    for name in ("website", "network", "daemons", "providers", "customize"):
        assert name in VIEW_ALIASES and "alias" in WEB_ONLY[name]
