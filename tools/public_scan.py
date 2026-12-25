#!/usr/bin/env python3
"""Scan a tree for secrets and personal values before it is published.

Generic secret patterns live here. Personal terms (a name, family names, domains, chat
ids) live in a file OUTSIDE the repository, one per line, read from `--terms` or
`~/.config/faraday/private-terms.txt`, so the repository never contains the list of what
it must not contain. Lines starting with `#` are comments. A path allowlist
(`.public-scan-allow`, `glob[:category]` per line) covers deliberate matches such as fake
tokens in test fixtures.

Owner-only paths (`ops/`, `data/`, `state/`, `.faraday/`, `.worktrees/`, databases, the
machine's own config) are a finding wherever they appear: an export that carries them is
the bug this scan exists to catch.

Exit 0 when clean, 1 when anything matches. Output is JSON.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
from pathlib import Path

GENERIC = {
    "aws-key": r"\bAKIA[0-9A-Z]{16}\b",
    "github-token": r"\bgh[pousr]_[A-Za-z0-9]{30,}\b",
    "openai-style-key": r"\bsk-[A-Za-z0-9_-]{20,}\b",
    "google-api-key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "slack-token": r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",
    "telegram-bot-token": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
    "private-key": r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    # A fake value says so: test, fake, dummy, example, placeholder, do-not-print, xxxx.
    "assigned-secret": r"""(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d)\b\s*[:=]\s*["'](?![^"']*(?:test|fake|dummy|example|placeholder|do-not|xxxx))[A-Za-z0-9_\-/+=.]{16,}["']""",
    "email": r"\b[A-Za-z0-9._%+-]+@(?!example\.(?:com|org)\b)[A-Za-z0-9.-]+\.(?!(?:test|invalid|example)\b)[A-Za-z]{2,}\b",
    "home-path": r"/home/(?!(?:user|runner|you|me|someone|owner|example|name)\b|<)[a-z][a-z0-9_-]{1,30}/",
    # No file is excused from this one: it is how a real address on a home network looks. Tests use 10.x.
    "home-network": r"\b192\.168\.\d{1,3}\.\d{1,3}\b",
    "lan-ip": r"\b(?:192\.168|10\.\d{1,3})\.\d{1,3}\.\d{1,3}\b",
    "telegram-chat-id": r"(?i)\bchat[_ -]?id\W{1,4}-?\d{8,13}\b",
}
# Paths that belong to one machine or one owner. Presence is a finding, not a greppable
# string, so they cannot be filtered out by an allowlist entry: fix the export instead.
OWNER_PATHS = ("ops", "data", "state", ".faraday", ".worktrees", "faraday.egg-info")
OWNER_FILES = ("config/config.yaml", "docs/FARADAY_HANDOFF.md", "FARADAY-GOALS.md")
# Suffixes a checkout produces for itself and never ships: databases, caches, builds.
OWNER_SUFFIXES = (".db", ".db-wal", ".db-shm", ".pyc", ".pyo", ".egg-info")
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".db", ".pyc", ".zip", ".gz", ".woff", ".woff2", ".ttf"}
DEFAULT_TERMS = Path("~/.config/faraday/private-terms.txt").expanduser()


def load_terms(path: Path | None) -> list[str]:
    target = path or DEFAULT_TERMS
    if not target.is_file():
        return []
    lines = (line.strip() for line in target.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def load_allow(root: Path) -> list[tuple[str, str]]:
    """`(glob, category)` pairs; a bare glob allows every category in a matching file."""
    allow = root / ".public-scan-allow"
    if not allow.is_file():
        return []
    pairs: list[tuple[str, str]] = []
    for line in allow.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            glob, _, category = line.partition(":")
            pairs.append((glob, category))
    return pairs


def allowed(allow: list[tuple[str, str]], rel: str, category: str) -> bool:
    return any(fnmatch.fnmatch(rel, g) and (not c or c == category) for g, c in allow)


def owner_path(rel: str) -> str:
    """The owner-only part of a path, or "" when the path may be published."""
    for part in OWNER_PATHS:
        if rel == part or rel.startswith(part + "/"):
            return part
    for name in OWNER_FILES:
        if rel == name:
            return name
    if rel.endswith(OWNER_SUFFIXES):
        return rel.rsplit("/", 1)[-1]
    return ""


def scan(root: Path, terms: list[str], files: list[Path] | None = None) -> list[dict[str, str | int]]:
    allow = load_allow(root)
    patterns = {name: re.compile(rx) for name, rx in GENERIC.items()}
    term_rx = [(term, re.compile(re.escape(term), re.IGNORECASE)) for term in terms]
    hits: list[dict[str, str | int]] = []
    candidates = files if files is not None else [p for p in root.rglob("*") if p.is_file()]
    for path in candidates:
        rel = path.relative_to(root).as_posix()
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        owned = owner_path(rel)
        if owned:
            hits.append({"file": rel, "line": 0, "category": "owner-path", "text": owned})
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for name, rx in patterns.items():
                if rx.search(line) and not allowed(allow, rel, name):
                    hits.append({"file": rel, "line": number, "category": name, "text": line.strip()[:100]})
            for term, rx in term_rx:
                if rx.search(line) and not allowed(allow, rel, "private-term"):
                    hits.append({"file": rel, "line": number, "category": "private-term", "text": f"<term #{terms.index(term) + 1}> " + line.strip()[:80]})
    return hits


def summary(hits: list[dict[str, str | int]]) -> dict[str, object]:
    by_cat: dict[str, int] = {}
    by_file: dict[str, int] = {}
    for hit in hits:
        by_cat[str(hit["category"])] = by_cat.get(str(hit["category"]), 0) + 1
        by_file[str(hit["file"])] = by_file.get(str(hit["file"]), 0) + 1
    top = dict(sorted(by_file.items(), key=lambda kv: -kv[1])[:15])
    return {"ok": not hits, "hits": len(hits), "files": len(by_file), "by_category": by_cat, "top_files": top}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--terms", default=None, help="private terms file (default ~/.config/faraday/private-terms.txt)")
    parser.add_argument("--summary", action="store_true", help="counts per category and file instead of every hit")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    hits = scan(root, load_terms(Path(args.terms) if args.terms else None))
    payload = summary(hits) if args.summary else {"ok": not hits, "hits": hits}
    print(json.dumps(payload, indent=2))
    return 0 if not hits else 1


if __name__ == "__main__":
    sys.exit(main())
