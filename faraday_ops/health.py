"""Health checks for the hub and its site.

Design rules, consistent with the verification gate:

* **Fail closed.** A check kind we do not understand is CRITICAL, never OK. A
  typo in config must not silently disable a watchdog.
* **Report what was measured.** Every finding carries the observed value, so a
  Telegram alert says "disk 91.4%" rather than "disk problem".
"""
from __future__ import annotations

import json
import shutil
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from .backup import latest_state_snapshot, verify_state_snapshot
from .browser_fallback import detect_wall


class Severity(str, Enum):
    OK = "ok"
    WARN = "warn"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _RANK[self.value]


_RANK = {Severity.OK.value: 0, Severity.WARN.value: 1, Severity.CRITICAL.value: 2}


@dataclass(frozen=True)
class Finding:
    """One observed fact about the host or the site."""

    check: str
    severity: Severity
    detail: str

    @property
    def ok(self) -> bool:
        return self.severity is Severity.OK

    def as_dict(self) -> dict[str, str]:
        return {"check": self.check, "severity": self.severity.value, "detail": self.detail}


def worst(severities: Iterable[Severity]) -> Severity:
    """The highest severity present; OK for an empty sequence."""
    highest = Severity.OK
    for severity in severities:
        if severity.rank > highest.rank:
            highest = severity
    return highest


# --------------------------------------------------------------------------
# Individual checks
# --------------------------------------------------------------------------
def check_http(
    url: str,
    *,
    expect_status: int = 200,
    timeout: float = 5.0,
    cfg: dict[str, Any] | None = None,
) -> Finding:
    """Is the site actually answering, and with the status we expect?"""
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        return Finding(f"http {url}", Severity.CRITICAL, f"HTTP {exc.code} from {url}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return Finding(f"http {url}", Severity.CRITICAL, f"unreachable after {timeout}s: {reason}")

    elapsed_ms = (time.perf_counter() - started) * 1000
    if status != expect_status:
        return Finding(
            f"http {url}",
            Severity.CRITICAL,
            f"HTTP {status}, expected {expect_status} ({elapsed_ms:.0f}ms)",
        )
    # When a config is provided, run the browser-fallback wall detector
    # on the response body so login / captcha / payment walls are caught.
    if cfg is not None:
        try:
            body = response.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            body = ""
        wall, _reason = detect_wall(url=url, html=body)
        if wall:
            return Finding(f"http {url}", Severity.WARN, f"Wall detected ({wall})")
    return Finding(f"http {url}", Severity.OK, f"HTTP {status} in {elapsed_ms:.0f}ms")


def check_disk(path: str | Path, *, warn_pct: float = 85.0, crit_pct: float = 95.0) -> Finding:
    """Disk pressure. Full disks are how a site silently stops serving."""
    target = Path(path)
    if not target.exists():
        return Finding(f"disk {target}", Severity.CRITICAL, "path does not exist")
    usage = shutil.disk_usage(target)
    used_pct = 100.0 * usage.used / usage.total if usage.total else 0.0
    detail = f"{used_pct:.1f}% used, {usage.free / 1e9:.1f}GB free of {usage.total / 1e9:.1f}GB"
    if used_pct >= crit_pct:
        return Finding(f"disk {target}", Severity.CRITICAL, detail)
    if used_pct >= warn_pct:
        return Finding(f"disk {target}", Severity.WARN, detail)
    return Finding(f"disk {target}", Severity.OK, detail)


def check_file_freshness(
    path: str | Path,
    *,
    max_age_hours: float,
    label: str | None = None,
    now: float | None = None,
) -> Finding:
    """Is the site database still being written to?

    A site that answers 200 while its database stopped changing is the failure
    HTTP checks cannot see. When SQLite runs in WAL mode, active writes update
    the sibling ``*-wal`` file without touching the main file's mtime, so use
    the newest mtime across both.
    """
    target = Path(path)
    name = label or f"file {target}"
    if not target.exists():
        return Finding(name, Severity.CRITICAL, f"missing: {target}")
    mtime = target.stat().st_mtime
    wal = Path(f"{target}-wal")
    # A reader alone creates an empty -wal stamped now; only a WAL holding writes counts.
    if wal.exists() and wal.stat().st_size > 0:
        mtime = max(mtime, wal.stat().st_mtime)
    age_h = ((now if now is not None else time.time()) - mtime) / 3600.0
    detail = f"last modified {age_h:.1f}h ago (limit {max_age_hours:.0f}h)"
    if age_h > max_age_hours * 2:
        return Finding(name, Severity.CRITICAL, detail)
    if age_h > max_age_hours:
        return Finding(name, Severity.WARN, detail)
    return Finding(name, Severity.OK, detail)


def check_snapshot(
    directory: str | Path,
    *,
    max_age_hours: float = 36.0,
    now: float | None = None,
) -> Finding:
    """Is the newest state snapshot recent and still internally consistent?

    A backup that stopped running and a backup that no longer verifies are both
    failures the timer itself cannot report; this check is what puts them in
    the same sweep as the site.
    """
    root = Path(directory)
    name = f"backup {root}"
    latest = latest_state_snapshot(root)
    if latest is None:
        return Finding(name, Severity.CRITICAL, f"no state snapshot in {root}")
    try:
        created = datetime.strptime(latest.name, "state-%Y%m%dT%H%M%S").replace(
            tzinfo=UTC
        )
        created_at = created.timestamp()
    except ValueError:
        created_at = latest.stat().st_mtime
    age_h = ((now if now is not None else time.time()) - created_at) / 3600.0
    detail = f"{latest.name} is {age_h:.1f}h old (limit {max_age_hours:.0f}h)"
    verified = verify_state_snapshot(latest)
    if not verified["ok"]:
        errors = "; ".join(verified["errors"][:3])
        return Finding(name, Severity.CRITICAL, f"{detail}; verification failed: {errors}")
    if age_h > max_age_hours * 2:
        return Finding(name, Severity.CRITICAL, detail)
    if age_h > max_age_hours:
        return Finding(name, Severity.WARN, detail)
    return Finding(name, Severity.OK, detail + ", verified")


def check_daemon_heartbeat(
    path: str | Path,
    *,
    max_age_s: float = 180.0,
    now: float | None = None,
) -> Finding:
    """Is the scheduler still looping, or only `active`?

    `Restart=always` recovers a daemon that exits; it cannot see one that is
    wedged with its unit still active. The loop rewrites `last_loop_at` on every
    beat, so a missing, unreadable or stale stamp is the difference between "no
    work needed" and "nothing is running". A missing state file is reported, not
    treated as a quiet machine: the scheduler has never looped here.
    """
    target = Path(path)
    name = f"daemon {target}"
    if not target.exists():
        return Finding(
            name, Severity.CRITICAL, f"missing: {target}; the scheduler has never looped here"
        )
    try:
        state = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return Finding(name, Severity.CRITICAL, f"unreadable state: {exc}")
    if not isinstance(state, dict):
        return Finding(name, Severity.CRITICAL, "state is not a JSON object")
    stamp = state.get("last_loop_at")
    if not stamp:
        return Finding(name, Severity.CRITICAL, "state has no last_loop_at: no loop is recorded")
    try:
        when = datetime.fromisoformat(str(stamp))
    except ValueError:
        return Finding(name, Severity.CRITICAL, f"unparseable last_loop_at: {stamp!r}")
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    age = max(0.0, (now if now is not None else time.time()) - when.timestamp())
    detail = f"last loop {age:.0f}s ago (limit {max_age_s:.0f}s)"
    if age > max_age_s:
        return Finding(name, Severity.CRITICAL, detail)
    return Finding(name, Severity.OK, detail)


def check_tls(
    host: str,
    *,
    port: int = 443,
    warn_days: int = 21,
    crit_days: int = 7,
    timeout: float = 5.0,
) -> Finding:
    """Certificate expiry, because an expired cert is an outage nobody announces."""
    name = f"tls {host}"
    context = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw, context.wrap_socket(
            raw, server_hostname=host
        ) as tls:
            cert = tls.getpeercert()
    except (TimeoutError, ssl.SSLError, OSError) as exc:
        return Finding(name, Severity.CRITICAL, f"handshake failed: {exc}")

    not_after = cert.get("notAfter") if cert else None
    if not not_after:
        return Finding(name, Severity.CRITICAL, "certificate has no expiry field")
    try:
        expires = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    except ValueError:
        return Finding(name, Severity.WARN, f"unparseable expiry: {not_after}")

    days = (expires - datetime.now(UTC)).days
    detail = f"expires in {days} days ({expires.date().isoformat()})"
    if days <= crit_days:
        return Finding(name, Severity.CRITICAL, detail)
    if days <= warn_days:
        return Finding(name, Severity.WARN, detail)
    return Finding(name, Severity.OK, detail)


# --------------------------------------------------------------------------
# Config-driven runner
# --------------------------------------------------------------------------
def check_site(url: str, *, label: str | None = None, timeout: float = 5.0) -> Finding:
    """A Faraday-built site's own /api/health snapshot, not just its status code.

    `live` is OK; `degraded` is WARN, naming the failing checks; anything
    unreachable, non-JSON or another status is CRITICAL.
    """
    name = label or f"site {url}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            snapshot = json.loads(response.read(512_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return Finding(name, Severity.CRITICAL, f"HTTP {exc.code} from {url}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return Finding(name, Severity.CRITICAL, f"unreachable: {getattr(exc, 'reason', exc)}")
    except ValueError as exc:
        return Finding(name, Severity.CRITICAL, f"health snapshot is not JSON: {exc}")
    status = str(snapshot.get("status") or "") if isinstance(snapshot, dict) else ""
    failing = [
        f"{check.get('name')}: {check.get('detail')}"
        for check in (snapshot.get("checks") or [] if isinstance(snapshot, dict) else [])
        if isinstance(check, dict) and not check.get("ok")
    ]
    if status == "live":
        return Finding(name, Severity.OK, "live")
    if status == "degraded":
        return Finding(name, Severity.WARN, "degraded - " + "; ".join(failing or ["no failing check named"]))
    return Finding(name, Severity.CRITICAL, f"unexpected status {status!r}")


def run_checks(specs: Sequence[dict[str, Any]]) -> list[Finding]:
    """Run the checks described by config. Unknown kinds are CRITICAL."""
    findings: list[Finding] = []
    for spec in specs:
        kind = str(spec.get("kind", "")).strip().lower()
        try:
            if kind == "http":
                findings.append(
                    check_http(
                        str(spec["url"]),
                        expect_status=int(spec.get("expect_status", 200)),
                        timeout=float(spec.get("timeout", 5.0)),
                    )
                )
            elif kind == "site":
                findings.append(
                    check_site(
                        str(spec["url"]),
                        label=str(spec.get("label") or "") or None,
                        timeout=float(spec.get("timeout", 5.0)),
                    )
                )
            elif kind == "disk":
                findings.append(
                    check_disk(
                        str(spec["path"]),
                        warn_pct=float(spec.get("warn_pct", 85.0)),
                        crit_pct=float(spec.get("crit_pct", 95.0)),
                    )
                )
            elif kind == "file":
                findings.append(
                    check_file_freshness(
                        str(spec["path"]),
                        max_age_hours=float(spec.get("max_age_hours", 24.0)),
                        label=str(spec.get("label") or "") or None,
                    )
                )
            elif kind == "snapshot":
                findings.append(
                    check_snapshot(
                        str(spec["path"]),
                        max_age_hours=float(spec.get("max_age_hours", 36.0)),
                    )
                )
            elif kind == "daemon":
                findings.append(
                    check_daemon_heartbeat(
                        str(spec["path"]),
                        max_age_s=float(spec.get("max_age_s", 180.0)),
                    )
                )
            elif kind == "tls":
                findings.append(
                    check_tls(
                        str(spec["host"]),
                        port=int(spec.get("port", 443)),
                        warn_days=int(spec.get("warn_days", 21)),
                        crit_days=int(spec.get("crit_days", 7)),
                    )
                )
            else:
                findings.append(
                    Finding(
                        f"check:{kind or '<empty>'}",
                        Severity.CRITICAL,
                        f"unknown check kind {kind!r} in config; refusing to treat it as healthy",
                    )
                )
        except KeyError as exc:
            findings.append(
                Finding(f"check:{kind}", Severity.CRITICAL, f"missing required key {exc} in config")
            )
    return findings
