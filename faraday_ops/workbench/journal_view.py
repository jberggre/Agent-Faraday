"""Plain-English Journal & Morning Report payload for the Dashboard Journal page."""
from __future__ import annotations

import contextlib
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config as config_mod

_SERVICE_CATALOG: tuple[tuple[str, str, str], ...] = (
    (
        "faraday-control.service",
        "Dashboard & Assistant API",
        "Serves this web app, manages your projects, and routes messages safely.",
    ),
    (
        "faraday-daemon.service",
        "Background Scheduler",
        "Tracks goals, scheduled tasks, and daily health checks automatically.",
    ),
    (
        "faraday-llama.service",
        "Local AI Engine",
        "Runs your private on-device AI models (Qwen, Gemma) on your GPU.",
    ),
    (
        "faraday-telegram-control.service",
        "Telegram Gateway",
        "Handles incoming Telegram messages and sends back replies and images.",
    ),
    (
        "faraday-nightshift.service",
        "Overnight Self-Build Worker",
        "Works through safe improvements on a separate review branch while you are away.",
    ),
)

_RUN_STATUS_LABELS = {
    "succeeded": ("ok", "Completed"),
    "done": ("ok", "Completed"),
    "running": ("warn", "Working now"),
    "queued": ("warn", "Starting"),
    "awaiting_approval": ("warn", "Waiting for your approval"),
    "cancelled": ("muted", "Stopped by you"),
    "failed": ("bad", "Did not finish"),
}


def _unit_active(unit: str) -> str:
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        return (res.stdout or res.stderr or "unknown").strip().splitlines()[0]
    except Exception:  # noqa: BLE001
        return "unknown"


def _unit_logs(unit: str, lines: int = 12) -> list[str]:
    try:
        res = subprocess.run(
            ["journalctl", "--user", "-u", unit, "-n", str(lines), "--no-pager", "-o", "short-iso"],
            capture_output=True,
            text=True,
            timeout=3.0,
        )
        return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
    except Exception:  # noqa: BLE001
        return []


def _explain_log_line(line: str) -> str:
    low = line.lower()
    if "started " in low:
        return "Service started cleanly."
    if "stopping " in low or "stopped " in low:
        return "Service restarted or stopped."
    if "self-build" in low or "backlog" in low:
        return "Scanning repository backlog for safe improvements."
    if "worktree" in low or "branch" in low:
        return "Working inside an isolated branch so your main files stay untouched."
    if "test" in low and ("passed" in low or "ok" in low):
        return "Automated checks passed."
    if "error" in low or "failed" in low or "traceback" in low:
        return "Recorded a diagnostic error (see technical details)."
    return line[-180:]


def _plain_run(row: dict[str, Any]) -> dict[str, Any]:
    raw_status = str(row.get("status") or "unknown").lower()
    tone, label = _RUN_STATUS_LABELS.get(raw_status, ("muted", raw_status.replace("_", " ").title()))
    workspace = str(row.get("workspace") or "")
    project_name = Path(workspace).name if workspace else "General chat"
    prompt = " ".join(str(row.get("prompt") or "").split())
    summary = prompt[:160] + ("…" if len(prompt) > 160 else "")
    reason = str(row.get("reason") or row.get("error") or "").strip()
    explanation = (
        "Worked inside an isolated copy so your main project stays safe."
        if row.get("worktree")
        else "Worked directly in the chat workspace."
    )
    if reason and raw_status not in ("succeeded", "done"):
        explanation = f"{reason}. {explanation}"
    return {
        "id": str(row.get("id") or ""),
        "project": project_name,
        "status_label": label,
        "tone": tone,
        "summary": summary or "Assistant task",
        "explanation": explanation,
        "at": str(row.get("updated_at") or row.get("created_at") or ""),
    }


def build_journal_report(cfg: dict[str, Any], store: Any = None) -> dict[str, Any]:
    """Assemble a plain-English report of Faraday's overnight work, recent runs, and services."""
    services: list[dict[str, Any]] = []
    nightshift_active = False
    for unit, plain_name, desc in _SERVICE_CATALOG:
        raw_state = _unit_active(unit)
        is_on = raw_state == "active"
        if unit == "faraday-nightshift.service":
            nightshift_active = is_on
            status_label = "Working overnight" if is_on else "Resting (not running)"
        else:
            status_label = "Running normally" if is_on else ("Not running" if raw_state == "inactive" else raw_state)
        services.append(
            {
                "unit": unit,
                "name": plain_name,
                "state": "ok" if is_on else ("muted" if raw_state == "inactive" else "warn"),
                "status_label": status_label,
                "explanation": desc,
            }
        )

    nightshift_logs = _unit_logs("faraday-nightshift.service", lines=10)
    nightshift_highlights = []
    for ln in nightshift_logs[-6:]:
        explained = _explain_log_line(ln)
        if explained not in nightshift_highlights:
            nightshift_highlights.append(explained)

    morning_md = ""
    with contextlib.suppress(Exception):
        morning_path = config_mod.data_dir(cfg) / "nightshift" / "MORNING.md"
        if morning_path.is_file():
            morning_md = morning_path.read_text(encoding="utf-8")[:6000]

    recent_runs: list[dict[str, Any]] = []
    if store is not None and hasattr(store, "list_runs"):
        with contextlib.suppress(Exception):
            recent_runs = [_plain_run(row) for row in (store.list_runs(limit=8) or [])]

    autonomy_notes: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        from ..control import api as control_api

        auto = control_api.autonomy_payload(cfg)
        for item in (auto.get("entries") or auto.get("history") or [])[:6]:
            if isinstance(item, dict):
                autonomy_notes.append(
                    {
                        "title": str(item.get("task") or item.get("kind") or "Background update"),
                        "detail": str(item.get("summary") or item.get("outcome") or item.get("status") or ""),
                        "at": str(item.get("at") or item.get("created_at") or ""),
                    }
                )

    headline = (
        "Faraday is actively running an overnight self-improvement pass on a safe review branch."
        if nightshift_active
        else "All core Faraday services are up and ready. Nightshift is currently idle."
    )

    files_explained = [
        {
            "file": "MORNING.md (Nightshift Report)",
            "plain_meaning": "A morning briefing showing what Faraday improved overnight, which tests passed, and which review branch holds the changes.",
        },
        {
            "file": "faraday-nightshift.service",
            "plain_meaning": "The background worker that runs self-build passes for up to 6 hours without touching your main branch.",
        },
        {
            "file": "faraday-daemon.service",
            "plain_meaning": "The always-on scheduler that checks your goals, runs timed tasks, and flags anything that needs your decision.",
        },
        {
            "file": "Worktree Copies (.worktrees/)",
            "plain_meaning": "Isolated sandboxes where Faraday edits guarded projects. Nothing enters your main folder until reviewed and approved.",
        },
    ]

    return {
        "ok": True,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "headline": headline,
        "nightshift": {
            "active": nightshift_active,
            "status_label": "Working overnight" if nightshift_active else "Idle",
            "highlights": nightshift_highlights,
            "raw_logs": nightshift_logs,
            "morning_report": morning_md,
        },
        "services": services,
        "recent_runs": recent_runs,
        "autonomy_notes": autonomy_notes,
        "files_explained": files_explained,
    }
