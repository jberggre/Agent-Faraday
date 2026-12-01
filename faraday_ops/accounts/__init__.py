"""Read-only account connections and merged daily brief."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError
from datetime import datetime
from typing import Any

from . import store
from .google import GoogleError


def brief(now: datetime | None = None) -> dict[str, Any]:
    """Read each connected account concurrently and merge successful results."""
    moment = now or datetime.now().astimezone()
    accounts, problems = store.scan()
    reports: list[dict[str, Any]] = []
    pool = ThreadPoolExecutor(max_workers=min(8, max(1, len(accounts))), thread_name_prefix="faraday-account")
    futures = {pool.submit(_read_account, item, moment): item for item in accounts}
    handled = set()
    try:
        try:
            completed = as_completed(futures, timeout=25) if futures else ()
            for future in completed:
                handled.add(future)
                item = futures[future]
                try:
                    reports.append(future.result())
                except Exception:  # noqa: BLE001 - isolate account-specific provider failures
                    reports.append(_failed(item, "Account data could not be read."))
        except TimeoutError:
            pass
        for future, item in futures.items():
            if future in handled:
                continue
            if future.done():
                try:
                    reports.append(future.result())
                except Exception:  # noqa: BLE001 - isolate account-specific provider failures
                    reports.append(_failed(item, "Account data could not be read."))
            else:
                future.cancel()
                reports.append(_failed(item, "Account read took too long."))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    reports.sort(key=lambda item: item["id"])

    parts: dict[str, dict[str, Any]] = {
        key: {"ok": True, "items": [], "error": ""}
        for key in ("calendar", "tasks", "mail")
    }
    for report in reports:
        for part in parts:
            piece = report[part]
            if not piece["ok"]:
                parts[part]["ok"] = False
                reason = f"{report['label']}: {piece['error']}"
                parts[part]["error"] = (
                    f"{parts[part]['error']}; {reason}" if parts[part]["error"] else reason
                )
            parts[part]["items"].extend(piece["items"])
    for name, part in parts.items():
        if problems:
            part["ok"] = False
            part["error"] = "; ".join(filter(None, [part["error"], "a connected account could not be read"]))
        elif not any(name in item.get("reads", ()) for item in accounts):
            # Nothing connected is not the same as nothing there.
            part["ok"], part["error"] = False, "no connected account reads this"
    for part in parts.values():
        seen: set[tuple[str, str, str]] = set()
        unique = []
        for item in part["items"]:
            key = (item.get("start", ""), item.get("end", ""), item.get("title", ""))
            if "start" in item:
                if key in seen:
                    continue
                seen.add(key)
            unique.append(item)
        part["items"] = unique
        def sort_key(entry: dict[str, Any]) -> tuple[int, float | str]:
            value = entry.get("start") or entry.get("due") or ""
            if isinstance(value, str):
                try:
                    return (0, datetime.fromisoformat(value).astimezone().timestamp())
                except ValueError:
                    pass
            return (1, str(value))

        part["items"].sort(key=sort_key)
    return {
        "ok": all(piece["ok"] for piece in parts.values()),
        "at": moment.isoformat(),
        "accounts": reports,
        "problems": problems,
        **parts,
    }


def _failed(account: dict[str, Any], error: str) -> dict[str, Any]:
    reads = account.get("reads", [])
    return {
        "id": account["id"],
        "label": account["label"],
        "provider": account["provider"],
        "ok": False,
        "error": error,
        **{
            part: {
                "ok": False if part in reads else True,
                "items": [],
                "error": error if part in reads else "",
            }
            for part in ("calendar", "tasks", "mail")
        },
    }


def _read_account(account: dict[str, Any], moment: datetime) -> dict[str, Any]:
    from . import oauth

    oauth.set_account_deadline(20)
    provider = account["provider"]
    if provider == "google":
        from .google import account_brief

        report = account_brief(account, moment)
    elif provider == "microsoft":
        from .microsoft import brief_account

        report = brief_account(account, moment)
    elif provider == "imap":
        from .imap import brief_account

        report = brief_account(account, moment)
    elif provider == "ics":
        from .ics import brief_account

        report = brief_account(account, moment)
    elif provider == "caldav":
        from .caldav import brief_account

        report = brief_account(account, moment)
    else:
        raise GoogleError("Unknown account provider.")
    report.update(
        {
            "id": account["id"],
            "label": account["label"],
            "provider": provider,
        }
    )
    for part in ("calendar", "tasks", "mail"):
        # What the owner did not ask this account for is neither shown nor counted as a failure.
        if part not in account["reads"]:
            report[part] = {"ok": True, "items": [], "error": ""}
    missed = len(report.get("not_understood") or [])
    if missed:
        report["calendar"]["ok"] = False
        why = f"{missed} event{'s' if missed > 1 else ''} could not be understood"
        report["calendar"]["error"] = "; ".join(filter(None, [report["calendar"]["error"], why]))
    report["ok"] = all(report[part]["ok"] for part in ("calendar", "tasks", "mail"))
    report.setdefault(
        "error",
        "; ".join(
            report[part]["error"]
            for part in ("calendar", "tasks", "mail")
            if not report[part]["ok"] and report[part]["error"]
        ),
    )
    for part in ("calendar", "tasks", "mail"):
        for item in report.get(part, {}).get("items", []):
            item["account"] = account["label"]
    return report


__all__ = ["brief", "store"]
