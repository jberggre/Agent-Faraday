"""Dashboard -> System: live re-probes of accounts and model lists, and the fix for each warning that has one.

Refresh asks again every time and keeps nothing between calls (the last answer is only written down so the
page can show when it was read). The probes are free: `agy models` lists what the account may use and the
local model server lists what it has pulled; neither asks a model anything. A fix is two steps: `fix_plan`
says what will happen and changes nothing, `apply_fix` runs it only when the owner confirmed, then checks
again and returns the new state of that one check.
"""
from __future__ import annotations

import contextlib
import json
import re
import subprocess
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .. import helper_overrides, offload, paths

PROBE_FILE = "system_probe.json"
_VERSION = re.compile(r"-(\d+(?:-\d+)*)(?:-(?:low|medium|high|xhigh))?$")
_LEVELS = ("medium", "high", "low", "xhigh")


def _run(argv: list[str], timeout: int = 20) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    return done.returncode, done.stdout


def _get(url: str) -> bytes | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=3) as reply:
            return reply.read(2_000_000)
    except (OSError, ValueError):
        return None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def parse_agy_models(text: str) -> list[str]:
    """Model ids from `agy models`: one `id<TAB>label` per line after a header line."""
    return [line.split("\t", 1)[0].strip() for line in text.splitlines() if "\t" in line and line.split("\t", 1)[0].strip()]


def _probe_agy(runner: Callable[..., tuple[int, str]]) -> dict[str, Any]:
    try:
        code, out = runner(["agy", "models"], timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "models": [], "error": f"agy could not be run ({type(exc).__name__})", "at": _now()}
    models = parse_agy_models(out)
    if code != 0 or not models:
        return {"ok": False, "models": [], "error": "agy models listed nothing; sign in with agy and try again", "at": _now()}
    return {"ok": True, "models": models, "error": "", "at": _now()}


def _probe_ollama(cfg: dict[str, Any], fetch: Callable[[str], bytes | None]) -> dict[str, Any]:
    host = str(((cfg.get("models") or {}).get("local_ollama_host")) or "").rstrip("/")
    if not host:
        return {"ok": False, "models": [], "error": "no local model host is set", "at": _now()}
    raw = fetch(f"{host}/api/tags")
    if raw is None:
        return {"ok": False, "models": [], "error": f"nothing answered at {host}", "at": _now()}
    try:
        names = [str(m.get("name")) for m in json.loads(raw).get("models", []) if isinstance(m, dict) and m.get("name")]
    except (ValueError, AttributeError):
        return {"ok": False, "models": [], "error": "the model server's answer could not be read", "at": _now()}
    return {"ok": True, "models": names, "error": "", "at": _now()}


def _model_of(command: tuple[str, ...]) -> str:
    if "--model" in command:
        index = command.index("--model")
        if index + 1 < len(command):
            return command[index + 1]
    return ""


def _kind(model: str) -> str:
    """`claude-sonnet-4-6` and `claude-sonnet-5-5-medium` are the same kind: `claude-sonnet`."""
    return _VERSION.sub("", model)


def _version(model: str) -> tuple[int, ...]:
    found = _VERSION.search(model)
    return tuple(int(part) for part in found.group(1).split("-")) if found else ()


def _replacement(model: str, listed: list[str]) -> str:
    kind = _kind(model)
    same = [m for m in listed if _kind(m) == kind and _version(m)]
    if not same:
        return ""
    newest = max(_version(m) for m in same)
    best = [m for m in same if _version(m) == newest]
    for level in _LEVELS:
        for m in best:
            if m.endswith(f"-{level}"):
                return m
    return best[0]


def _helper_checks(cfg: dict[str, Any], probes: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        specs = offload.providers(cfg)
    except offload.OffloadError:
        return rows
    agy = probes.get("agy") or {}
    for name, provider in specs.items():
        if provider.binary != "agy" or not provider.blocked_reason:
            continue
        model = _model_of(provider.command)
        if not model:
            continue
        check_id = f"helper-model:{name}"
        base = {"id": check_id, "label": f"{name}: model {model}", "source": "agy models", "checked_at": agy.get("at", "")}
        if not agy.get("ok"):
            rows.append({
                **base, "state": "warn", "fix": None,
                "detail": f"Still marked blocked: {provider.blocked_reason}. The live check could not read the model list: {agy.get('error', 'no answer')}.",
                "how_to": "Run `agy models` in a terminal. If it lists nothing, sign in with `agy`, then choose Refresh.",
            })
            continue
        listed = agy["models"]
        if model in listed:
            rows.append({
                **base, "state": "warn",
                "detail": f"Config still says this helper is blocked, but Antigravity lists {model} for this account now.",
                "fix": {"kind": "unblock", "model": "", "summary": f"Lift the block on {name}; it keeps using {model}."},
                "how_to": "",
            })
            continue
        replacement = _replacement(model, listed)
        if replacement:
            rows.append({
                **base, "state": "warn",
                "detail": f"Antigravity does not list {model}, but it lists {replacement}.",
                "fix": {"kind": "repoint", "model": replacement, "summary": f"Use {replacement} instead of {model} for {name} and lift the block."},
                "how_to": "",
            })
        else:
            rows.append({
                **base, "state": "warn", "fix": None,
                "detail": f"Antigravity does not list {model} for this account, and lists no newer model of that kind.",
                "how_to": f"Check that your Antigravity plan includes {model}, or edit the model for {name} in config/config.yaml.",
            })
    return rows


def _local_checks(cfg: dict[str, Any], probes: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    ollama = probes.get("ollama") or {}
    if not ollama:
        return rows
    if not ollama.get("ok"):
        rows.append({
            "id": "ollama", "label": "Local model server", "state": "bad", "fix": None, "source": "ollama",
            "checked_at": ollama.get("at", ""), "detail": ollama.get("error", ""),
            "how_to": "Start it with `ollama serve`, or check models.local_ollama_host in Settings.",
        })
        return rows
    pulled = set(ollama["models"])
    roster = ((cfg.get("models") or {}).get("roster")) or {}
    for seat, spec in roster.items():
        model = str((spec or {}).get("model") or "") if isinstance(spec, dict) else ""
        if model and model not in pulled and f"{model}:latest" not in pulled:
            rows.append({
                "id": f"local-model:{seat}", "label": f"{seat}: {model}", "state": "warn", "fix": None, "source": "ollama",
                "checked_at": ollama.get("at", ""), "detail": f"{model} is not pulled on this computer.",
                "how_to": f"Pull it with `ollama pull {model}`; the download is large, so Faraday does not start it for you.",
            })
    return rows


def _write_probe(report: dict[str, Any]) -> None:
    with contextlib.suppress(OSError):
        paths.state_file(PROBE_FILE).write_text(json.dumps(report, indent=2), encoding="utf-8")


def refresh(
    cfg: dict[str, Any],
    *,
    runner: Callable[..., tuple[int, str]] = _run,
    fetch: Callable[[str], bytes | None] = _get,
) -> dict[str, Any]:
    """Probe accounts and model lists now. Nothing is read from an earlier answer."""
    probes: dict[str, Any] = {"agy": _probe_agy(runner), "ollama": _probe_ollama(cfg, fetch)}
    report = {"at": _now(), "probes": probes, "checks": _helper_checks(cfg, probes) + _local_checks(cfg, probes)}
    _write_probe(report)
    return report


def _find(report: dict[str, Any], check_id: str) -> dict[str, Any] | None:
    return next((row for row in report["checks"] if row["id"] == check_id), None)


def fix_plan(cfg: dict[str, Any], check_id: str, *, runner=_run, fetch=_get) -> dict[str, Any]:
    """What the fix would do, from a live check. Changes nothing."""
    row = _find(refresh(cfg, runner=runner, fetch=fetch), check_id)
    if row is None or not row.get("fix"):
        return {"ok": False, "reason": "There is no automatic fix for this warning.", "how_to": (row or {}).get("how_to", "")}
    fix = row["fix"]
    steps = [fix["summary"]]
    if fix["kind"] == "repoint":
        steps.append(f"Faraday will ask `agy` for the model {fix['model']} from now on; config/config.yaml is not edited.")
    steps.append("The change is kept in Faraday's own state and can be put back.")
    steps.append("Then Faraday checks this warning again.")
    return {"ok": True, "id": check_id, "summary": fix["summary"], "steps": steps, "confirm_required": True}


def apply_fix(cfg: dict[str, Any], check_id: str, *, confirmed: bool, runner=_run, fetch=_get) -> dict[str, Any]:
    """Run the fix only when confirmed and still supported by a fresh probe; then check that item again."""
    if confirmed is not True:
        return {"ok": False, "reason": "Confirm the fix first; nothing was changed."}
    row = _find(refresh(cfg, runner=runner, fetch=fetch), check_id)
    if row is None or not row.get("fix"):
        return {"ok": False, "reason": "The live check no longer supports this fix; nothing was changed."}
    name = check_id.split(":", 1)[1]
    fix = row["fix"]
    helper_overrides.set_override(name, model=fix.get("model", ""), reason=fix["summary"])
    again = refresh(cfg, runner=runner, fetch=fetch)
    after = _find(again, check_id)
    if after is None:
        after = {"id": check_id, "label": row["label"], "state": "ok", "fix": None, "how_to": "", "detail": "Fixed: no warning remains.", "checked_at": again["at"]}
    return {"ok": True, "rechecked": True, "check": after, "checks": again["checks"], "at": again["at"]}


def undo_fix(cfg: dict[str, Any], name: str) -> bool:
    return helper_overrides.clear(name)
