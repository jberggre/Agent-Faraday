#!/usr/bin/env python3
"""Is every shipped connector still on npm, open, and from where the catalog says? Does it start?

Reads the registry for every entry. Starts only what is named with --start, away from the owner's own
settings and keys; that downloads and runs the named package.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops import connectors

MAX_BYTES = 2_000_000
_GITHUB = re.compile(r"(?i)(?:github\.com[/:]|^github:)([^/\s]+)/([^/\s#]+?)(?:\.git)?/*$")
Fetch = Callable[[str], Any]


def _repository(value: Any) -> tuple[str, str] | None:
    found = _GITHUB.search(str(value.get("url") if isinstance(value, dict) else value or ""))
    return (found[1].lower(), found[2].lower()) if found else None


def check(entry: connectors.Connector, *, fetch: Fetch) -> list[str]:
    """What is wrong with this entry, going by the registry; nothing when it is fine."""
    end = f"@{entry.version}"
    pinned = [str(arg) for arg in (entry.mcp or {}).get("args") or [] if str(arg).endswith(end)]
    if len(pinned) != 1:
        return ["version is not pinned in its arguments"]
    package = pinned[0].removesuffix(end)
    try:
        data = fetch(f"https://registry.npmjs.org/{package.replace('/', '%2f')}/{entry.version}")
    except (OSError, ValueError):
        return ["could not be reached"]
    if not isinstance(data, dict):
        return ["does not exist on npm"]
    said = []
    if data.get("version") != entry.version:
        said.append(f"version is {data.get('version')!r} there")
    if data.get("deprecated"):
        said.append(f"deprecated: {str(data['deprecated'])[:160]}")
    license_ = str(data.get("license") or "")
    if license_ != entry.license and not license_.startswith("SEE LICENSE"):
        said.append(f"license is {license_!r} there")
    if _repository(data.get("repository")) != _repository(entry.source):
        said.append(f"source is {data.get('repository')!r} there")
    return said


def real_fetch(url: str) -> Any:
    try:
        with urllib.request.urlopen(url, timeout=20) as reply:
            raw = reply.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if len(raw) > MAX_BYTES:
        raise OSError("the answer is too long")
    return json.loads(raw)


@contextlib.contextmanager
def _away_from_the_owner() -> Iterator[None]:
    """A home of its own, and none of the owner's keys."""
    kept = dict(os.environ)
    with tempfile.TemporaryDirectory(prefix="faraday-catalog-", ignore_cleanup_errors=True) as folder:
        own = {key: kept[key] for key in ("PATH", "LANG") if key in kept}
        try:
            os.environ.clear()
            os.environ.update(own, HOME=folder, FARADAY_HOME=str(Path(folder) / ".faraday"))
            yield
        finally:
            os.environ.clear()
            os.environ.update(kept)


def real_start(entry: connectors.Connector) -> list[str]:
    from faraday_ops.workbench.mcp import McpManager

    with _away_from_the_owner():
        manager = McpManager(config_path=REPO_ROOT / "config" / "mcp_servers.yaml", repo_root=REPO_ROOT)
        try:
            connectors.install(entry.id)
            return list(connectors.enable(entry.id, manager)["tools"])
        finally:
            manager.close()


def _dated(text: str, dates: dict[str, tuple[str, str]]) -> str | None:
    """The file with only those entries' dates changed; None when one has no date line."""
    blocks = re.split(r"(?m)^(?=[ ]*- )", text)
    left = set(dates)
    for number, block in enumerate(blocks):
        found = re.search(r"(?m)^[ ]*(?:- )?id:[ ]*['\"]?([a-z0-9-]+)['\"]?[ ]*$", block)
        if not found or found[1] not in left:
            continue
        done = 0
        for field, value in zip(("checked_at", "checked_version"), dates[found[1]], strict=True):
            block, count = re.subn(
                rf"(?m)^([ ]*(?:- )?{field}:).*$", lambda m, value=value: f"{m[1]} {json.dumps(value)}", block
            )
            done += count
        if done == 2:
            blocks[number] = block
            left.discard(found[1])
    return None if left else "".join(blocks)


def main(
    argv: list[str] | None = None, *, fetch: Fetch | None = None,
    start: Callable[[connectors.Connector], list[str]] | None = None, today: str | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", action="append", default=[], metavar="ID", help="also download and start this one")
    parser.add_argument("--write", action="store_true", help="date what started, undate what did not")
    parser.add_argument("--catalog", type=Path, default=connectors.CATALOG)
    args = parser.parse_args(argv)
    rows = {row.id: row for row in connectors._read_shipped(args.catalog) if row.kind == "mcp" and not (row.mcp or {}).get("url")}
    wrong = bool(connectors.problems(args.catalog))
    for said in connectors.problems(args.catalog):
        print(said)
    dates: dict[str, tuple[str, str]] = {}
    for name in sorted(set(args.start) - set(rows)):
        print(f"{name}: not in the catalog")
        wrong = True
    for row in rows.values():
        said = check(row, fetch=fetch or real_fetch)
        line = "; ".join(said) or "ok"
        if row.id in args.start and not said:
            try:
                tools = (start or real_start)(row)
            except (RuntimeError, OSError, ValueError) as exc:
                tools, line = [], f"did not start: {type(exc).__name__}: {str(exc)[:200]}"
            if tools:
                line = f"ok, started, {len(tools)} tools"
            elif line == "ok":
                line = "started, but offers nothing"
            dates[row.id] = (today or date.today().isoformat(), row.version) if tools else ("", "")
            wrong = wrong or not tools
        elif row.id in args.start:
            dates[row.id] = ("", "")  # withdrawn or changed there: what was checked no longer stands
        wrong = wrong or bool(said)
        print(f"{row.id}: {line}")
    if args.write and dates:
        made = _dated(args.catalog.read_text(encoding="utf-8"), dates)
        if made is None:
            print("nothing written: an entry has no checked_at line")
            return 1
        args.catalog.write_text(made, encoding="utf-8")
    return int(wrong)


if __name__ == "__main__":
    raise SystemExit(main())
