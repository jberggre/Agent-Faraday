"""Reply comparison, the helper probe, usage, the file watch and connector sharing."""
from __future__ import annotations

import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import usage_widget as usage_widget_mod
from . import watchlog
from .offload_config import _offload_cfg, _log_dir, Provider

PROBE_TIMEOUT_S = 3.0


def _normalise_reply(text: str) -> str:
    """Whitespace-insensitive form, so two agents that agree compare equal."""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in (text or "").splitlines()]
    return "\n".join(line for line in lines if line).strip()


def compare_replies(outcomes: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Whether the agents that answered agree - and no claim beyond that.

    `identical` and `equivalent` name the first reply because the two are the same
    text to a normaliser. `divergent` deliberately names no winner: only the
    verification gate can say which is correct, and picking the fastest one would
    turn an unverified text into an unverified verdict.
    """
    answered = [
        entry
        for entry in (outcomes or [])
        if entry.get("ok") and str(entry.get("stdout") or "").strip()
    ]
    if not answered:
        return {"agreement": "none", "winner": None, "providers": [], "diff": ""}
    names = [str(entry.get("provider") or "unknown") for entry in answered]
    if len(answered) == 1:
        return {"agreement": "single", "winner": names[0], "providers": names, "diff": ""}
    left = _normalise_reply(str(answered[0].get("stdout") or ""))
    right = _normalise_reply(str(answered[1].get("stdout") or ""))
    if left == right:
        return {"agreement": "identical", "winner": names[0], "providers": names, "diff": ""}
    ratio = difflib.SequenceMatcher(None, left, right).ratio()
    diff = "\n".join(
        list(
            difflib.unified_diff(
                left.splitlines(),
                right.splitlines(),
                fromfile=names[0],
                tofile=names[1],
                lineterm="",
                n=2,
            )
        )[:60]
    )[:4000]
    if ratio >= 0.9:
        return {"agreement": "equivalent", "winner": names[0], "providers": names, "diff": diff}
    return {"agreement": "divergent", "winner": None, "providers": names, "diff": diff}


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------
def _probe(provider: Provider) -> str | None:
    if os.environ.get("FARADAY_NO_HELPER_PROBE") == "1":
        return None
    binary = shutil.which(provider.binary)
    if not binary or not provider.probe_args:
        return None
    try:
        result = subprocess.run(
            [binary, *provider.probe_args],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    first = (result.stdout or result.stderr).strip().splitlines()
    return first[0][:80] if first else None


def _allowance(cfg: dict[str, Any]) -> list[str]:
    """What the owner's usage widget says, one plain line each; empty when it is off or not answering."""
    try:
        said = usage_widget_mod.read(cfg)
    except Exception:  # noqa: BLE001 - the owner's widget never decides whether anything can be asked
        return []
    if not said["ok"]:
        return [] if said["reason"] in ("off", "not checked yet") else [f"usage widget: {said['reason']}"]
    lines = []
    for row in said["rows"]:
        used = row["problem"] or ("no limit" if row["unlimited"] else "not known")
        if not row["problem"] and row["used_percent"] is not None:
            used = f"{row['used_percent']:g}% used ({row['window']})"
        lines.append(f"{row['name']}: {used}{'' if row['fresh'] and not row['old'] else ', an old reading'}")
    return lines


def _uncapped_names(cfg: dict[str, Any]) -> set[str]:
    """Providers that do not spend the free-CLI daily cap (local models)."""
    specs = _offload_cfg(cfg).get("providers") or []
    return {
        str(spec.get("name") or "").strip()
        for spec in specs
        if isinstance(spec, dict) and not bool(spec.get("counts_against_cap", True))
    }


def usage(
    cfg: dict[str, Any],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Runs recorded today, from the transcripts. Dry runs are not counted.

    `runs` is the number that counts toward the cap, so a local model's runs are
    excluded; `total_runs` still reports everything the scoreboard sees.
    """
    directory = _log_dir(cfg, log_dir)
    day = (now or datetime.now(UTC)).strftime("%Y%m%d")
    files = sorted(directory.glob(f"{day}T*.json")) if directory.is_dir() else []
    by_provider: Counter[str] = Counter()
    uncapped = _uncapped_names(cfg)
    failed = 0
    retries = 0
    capped_runs = 0
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        name = str(payload.get("provider") or "unknown")
        by_provider[name] += 1
        if int(payload.get("attempt") or 1) > 1:
            retries += 1  # seen by the scoreboard, not charged against the cap again
        elif name not in uncapped:
            capped_runs += 1
        if not payload.get("ok"):
            failed += 1
    node = _offload_cfg(cfg)
    return {
        "date": day,
        "retries": retries,
        "runs": capped_runs,
        "total_runs": len(files),
        "uncapped_runs": len(files) - capped_runs,
        "failed": failed,
        "by_provider": dict(by_provider),
        "daily_cap": int(node.get("max_runs_per_day", 0) or 0),
    }


def _watch_data_dir(log_dir: str | os.PathLike[str] | None) -> Path | None:
    return Path(log_dir).parent if log_dir else None


def _start_watch(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    log_dir: str | os.PathLike[str] | None,
    env: dict[str, str] | None,
) -> watchlog.WatchLog | None:
    """Start a view of this run, never a condition of the run itself."""
    if watchlog.mode(cfg) == "off":
        return None
    try:
        watcher = watchlog.create(
            cfg,
            name,
            prompt,
            data_dir=_watch_data_dir(log_dir),
            prompt=prompt,
            env=env,
        )
        watcher.note("piped CLI output may be block-buffered; times are arrival times")
        watchlog.open_window(watcher, cfg)
        return watcher
    except Exception:  # noqa: BLE001 - a view must not fail a helper
        return None


def _finish_watch(
    watcher: watchlog.WatchLog | None, result: dict[str, Any], final: bool = True
) -> None:
    if watcher is None or not final:
        return
    with contextlib.suppress(Exception):
        watcher.finish(result)


def _watch_sink(watcher: watchlog.WatchLog | None, *, stream: str = "stdout"):
    if watcher is None:
        return None

    def deliver(text: str) -> None:
        with contextlib.suppress(Exception):
            watcher.append(text, stream=stream)

    return deliver

_CONNECTOR_TARGETS: dict[str, tuple[str, str]] = {
    "claude": ("claude", ".mcp.json"),
    "copilot": ("copilot", ".mcp.json"),
    "copilot-review": ("copilot", ".mcp.json"),
    "opencode": ("opencode", "opencode.json"),
    "opencode-zen": ("opencode", "opencode.json"),
}


def _share_connectors(
    cfg: dict[str, Any], name: str, provider: Any, workdir: Path
) -> str | None:
    """Project the shared MCP servers into the helper's own worktree (opt-in).

    Writes only `<workdir>/.mcp.json` or `<workdir>/opencode.json`, never the
    owner's home. Returns a note on failure; a projection must not fail a run.
    """
    if not config_mod.get(cfg, "offload", "share_connectors", default=False):
        return None
    binary = Path(str(provider.command[0])).name.lower() if provider.command else ""
    entry = _CONNECTOR_TARGETS.get(name.strip().lower()) or _CONNECTOR_TARGETS.get(binary)
    if entry is None:
        return None
    from . import connect_export
    import yaml

    target_name, filename = entry
    try:
        servers = connect_export.shareable(cfg=cfg)
        connect_export.apply(
            connect_export.TARGETS[target_name], Path(workdir) / filename, servers
        )
    except (connect_export.ExportError, OSError, yaml.YAMLError) as exc:
        return f"connectors not shared: {exc}"
    return None
