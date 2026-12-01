"""Guided setup steps and plain failure messages for MCP add-ons."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

from . import connectors

_FOLDER_NAME_RE = re.compile(r"_(ROOT|DIR|FOLDER|PATH)$")
_FALLBACK_TEXT = "This add-on asks for it. Its publisher says where to get it."
_TEST_TEXT = "Faraday starts it once and asks what it offers. It is on only if it answers."

# "No such file" is as often the folder the person chose, whose path may hold any word; so the program itself
# has to be what was not found.
_PROGRAM = r"(?:npx|uvx|node|npm|uv)"
_PROGRAM_RE = re.compile(
    rf"command not found|not found:\s*{_PROGRAM}\b|\b{_PROGRAM}: not found|\bspawn\s+(?:\S*/)?{_PROGRAM}\s+enoent"
    rf"|no such file or directory: ['\"](?:[^'\"]*/)?{_PROGRAM}['\"]",
    re.IGNORECASE,
)
_AUTH_RE = re.compile(
    r"\b(?:401|403)\b|unauthorized|forbidden|invalid token|authentication",
    re.IGNORECASE,
)
_NPM_404_RE = re.compile(r"\be404\b|not in this registry", re.IGNORECASE)
_ANY_404_RE = re.compile(r"\b404\b")
_NPM_RE = re.compile(r"npm", re.IGNORECASE)
_NETWORK_RE = re.compile(
    r"\benotfound\b|\beai_again\b|\bgetaddrinfo\b|network is unreachable|connection refused|\beconnrefused\b",
    re.IGNORECASE,
)
_TIMEOUT_RE = re.compile(r"timeout|timed out|did not answer", re.IGNORECASE)
_PERMISSION_RE = re.compile(r"\beacces\b|permission denied", re.IGNORECASE)
_MISSING_DIR_RE = re.compile(r"does not exist|not a directory|\benotdir\b|\benoent\b|no such file", re.IGNORECASE)
_STILL_NEEDS_RE = re.compile(r"it still needs", re.IGNORECASE)


def _fallback_kind(name: str) -> str:
    return "folder" if _FOLDER_NAME_RE.search(name) else "key"


def steps(
    connector: connectors.Connector,
    environ: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return ordered setup steps for an MCP connector without any secret values."""
    env = os.environ if environ is None else environ
    out: list[dict[str, Any]] = [
        {
            "kind": "about",
            "env": "",
            "title": "What it does",
            "text": connector.summary,
            "link": "",
            "done": True,
        }
    ]
    catalog_setup = connector.setup if isinstance(connector.setup, dict) else {}
    for name in connector.needs:
        raw_val = env.get(name)
        done = isinstance(raw_val, str) and bool(raw_val.strip())
        entry = catalog_setup.get(name)
        if isinstance(entry, dict) and entry:
            kind = str(entry.get("kind") or "").strip()
            if kind not in {"key", "folder", "value"}:
                kind = _fallback_kind(name)
            title = str(entry.get("title") or "").strip()
            text = str(entry.get("text") or "").strip()
            raw_link = str(entry.get("link") or "").strip()
            link = raw_link if connectors._https_source(raw_link) else ""
        else:
            kind = _fallback_kind(name)
            title = f"A folder called {name}" if kind == "folder" else f"A value called {name}"
            text = _FALLBACK_TEXT
            link = connector.source.strip() if connectors._https_source(connector.source) else ""
        out.append(
            {
                "kind": kind,
                "env": name,
                "title": title,
                "text": text,
                "link": link,
                "done": done,
            }
        )
    out.append(
        {
            "kind": "test",
            "env": "",
            "title": "Try it",
            "text": _TEST_TEXT,
            "link": "",
            "done": connectors.enabled(connector),
        }
    )
    return out


def words(reason: str, *, key: bool = True, folder: bool = True) -> str:
    """One plain sentence for why it did not start. `key` and `folder`: whether the add-on asks for one at all."""
    text = str(reason or "")
    if _PROGRAM_RE.search(text):
        return "A program it needs (Node.js or uv) is not on this computer."
    if _AUTH_RE.search(text) and not key:
        return "It was refused by the service or the place it comes from."
    if _AUTH_RE.search(text):
        return "The key was not accepted. Check that you copied all of it."
    if _NPM_404_RE.search(text) or (_ANY_404_RE.search(text) and _NPM_RE.search(text)):
        return "That version could not be found where it is published."
    if _NETWORK_RE.search(text):
        return "The internet or the service could not be reached."
    if _TIMEOUT_RE.search(text):
        return "It did not answer in time. The first start can be slow; try once more."
    if _PERMISSION_RE.search(text):
        return "It was not allowed to open something it needs."
    if folder and _MISSING_DIR_RE.search(text):
        return "The folder you chose is not there."
    if _STILL_NEEDS_RE.search(text):
        return "Something is still missing above."
    return "It did not start. The reason is under Details."
