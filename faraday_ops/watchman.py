"""The deterministic security sweep. No model, no GPU, no surprises.

`docs/DAEMON.md` section 4. Four checks that a machine can actually make:

* dependencies — `npm audit --omit=dev --json` in the site directory;
* query construction — a static scan for template literals or string
  concatenation inside `prepare(` / `exec(`;
* surface — security headers and certificate expiry on the public URL;
* privacy — camera EXIF in the directories a public image would be copied from.

A check that cannot run reports `available: false` with the reason. It is never
silently clean: "no findings" and "did not look" must not read the same in a
digest.

**No patch generation.** `gh` is not installed and the gate has no sandbox, so a
model-written patch here would be unverified and unpublishable. Findings go to
`needs_owner` with evidence; remediation stays a human step until both exist.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import health
from . import needs_owner as needs_owner_mod
from .health import Severity

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff")
SOURCE_SUFFIXES = (".js", ".mjs", ".cjs", ".ts")
SKIP_DIRS = {"node_modules", ".git", "dist", "build", ".next", "coverage"}
DEFAULT_HEADERS = (
    "content-security-policy",
    "strict-transport-security",
    "x-content-type-options",
    "x-frame-options",
)
DEFAULT_CADENCE_HOURS = 24.0

# Template literal or concatenation fed straight to a statement builder.
# `.prepare`/`.exec` take SQL by definition. `.run`/`.all`/`.get` also belong to
# HTTP clients and to bound parameters (`stmt.run(`uploads/${name}`, id)`), so
# they only count when the literal itself starts with an SQL verb.
SQL_VERB = r"(?:select|insert|update|delete|replace|create|drop|alter|pragma|with)\b"
QUERY_PATTERNS = (
    re.compile(r"\.(?:prepare|exec)\(\s*`[^`]*\$\{"),
    re.compile(rf"\.(?:run|all|get)\(\s*`\s*{SQL_VERB}[^`]*\$\{{", re.IGNORECASE),
    re.compile(r"\.(?:prepare|exec|run|all|get)\([^)\n]*\+\s*(?:req|request|params|query|body|id)\b"),
)
EXIF_PRIVATE = {34853: "GPS", 271: "camera make", 272: "camera model", 42033: "body serial"}


@dataclass
class Finding:
    check: str
    severity: Severity
    title: str
    detail: str
    evidence: str
    tool: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "severity": self.severity.value,
            "title": self.title,
            "detail": self.detail,
            "evidence": self.evidence,
            "tool": self.tool,
        }


def _unavailable(name: str, reason: str) -> dict[str, Any]:
    return {"check": name, "available": False, "reason": reason, "findings": []}


# --------------------------------------------------------------------------
# Dependencies
# --------------------------------------------------------------------------
def npm_audit(
    cwd: str | Path | None, *, run: Callable[..., Any] | None = None, timeout: float = 180.0
) -> dict[str, Any]:
    if not cwd:
        return _unavailable("dependencies", "no site directory configured")
    root = Path(cwd)
    if not root.is_dir():
        return _unavailable("dependencies", f"{root} does not exist on this node")
    if not (root / "package.json").is_file():
        return _unavailable("dependencies", f"no package.json in {root}")
    binary = shutil.which("npm")
    if not binary:
        return _unavailable("dependencies", "npm is not installed")
    runner = run or subprocess.run
    try:
        result = runner(
            [binary, "audit", "--omit=dev", "--json"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _unavailable("dependencies", f"npm audit did not complete: {exc}")
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return _unavailable(
            "dependencies", f"npm audit printed no JSON (exit {result.returncode})"
        )

    findings: list[Finding] = []
    for name, entry in (payload.get("vulnerabilities") or {}).items():
        severity = str((entry or {}).get("severity") or "low").lower()
        if severity in ("info", "low"):
            continue
        rank = Severity.CRITICAL if severity in ("high", "critical") else Severity.WARN
        via = (entry or {}).get("via") or []
        advisory = next(
            (item.get("title") for item in via if isinstance(item, dict) and item.get("title")),
            str(via[:1]),
        )
        findings.append(
            Finding(
                check="dependencies",
                severity=rank,
                title=f"{name}: {severity} advisory",
                detail=str(advisory)[:400],
                evidence=f"npm audit --omit=dev in {root}",
                tool="npm audit",
            )
        )
    return {"check": "dependencies", "available": True, "reason": "", "findings": findings}


# --------------------------------------------------------------------------
# Query construction
# --------------------------------------------------------------------------
def _source_files(root: Path, limit: int = 400) -> list[Path]:
    files: list[Path] = []
    for candidate in root.rglob("*"):
        if len(files) >= limit:
            break
        if not candidate.is_file() or candidate.suffix not in SOURCE_SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in candidate.parts):
            continue
        files.append(candidate)
    return files


def query_scan(
    root: str | Path | None, *, files: list[Path] | None = None, max_bytes: int = 2_000_000
) -> dict[str, Any]:
    if not root:
        return _unavailable("query construction", "no site directory configured")
    base = Path(root)
    if not base.is_dir():
        return _unavailable("query construction", f"{base} does not exist on this node")
    targets = files if files is not None else _source_files(base)
    findings: list[Finding] = []
    for path in targets:
        try:
            if path.stat().st_size > max_bytes:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if any(pattern.search(line) for pattern in QUERY_PATTERNS):
                try:
                    shown = str(path.relative_to(base))
                except ValueError:
                    shown = str(path)
                findings.append(
                    Finding(
                        check="query construction",
                        severity=Severity.CRITICAL,
                        title="unparameterised SQL",
                        detail=line.strip()[:200],
                        evidence=f"{shown}:{number}",
                        tool="static scan",
                    )
                )
    return {"check": "query construction", "available": True, "reason": "", "findings": findings}


# --------------------------------------------------------------------------
# Surface
# --------------------------------------------------------------------------
def _fetch_headers(url: str, *, timeout: float = 8.0) -> dict[str, str]:
    last: Exception | None = None
    for method in ("HEAD", "GET"):
        request = urllib.request.Request(url, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return {key.lower(): value for key, value in response.headers.items()}
        except (urllib.error.URLError, OSError) as exc:  # HEAD may be refused
            last = exc
            continue
    raise RuntimeError(f"cannot read headers from {url}: {last}")


def header_probe(
    url: str | None,
    *,
    required: tuple[str, ...] = DEFAULT_HEADERS,
    fetch: Callable[[str], dict[str, str]] | None = None,
) -> dict[str, Any]:
    if not url:
        return _unavailable("headers", "no public URL configured")
    reader = fetch or _fetch_headers
    try:
        headers = reader(url)
    except Exception as exc:  # noqa: BLE001 - a probe failure is a stated result
        return _unavailable("headers", str(exc))
    missing = [name for name in required if name not in {k.lower() for k in headers}]
    if not missing:
        return {"check": "headers", "available": True, "reason": "", "findings": []}
    return {
        "check": "headers",
        "available": True,
        "reason": "",
        "findings": [
            Finding(
                check="headers",
                severity=Severity.WARN,
                title=f"missing {len(missing)} security header(s)",
                detail=", ".join(missing),
                evidence=url,
                tool="header probe",
            )
        ],
    }


def tls_probe(
    host: str | None, *, probe: Callable[..., health.Finding] | None = None
) -> dict[str, Any]:
    if not host:
        return _unavailable("tls", "no public host configured")
    checker = probe or health.check_tls
    result = checker(host)
    if result.severity is Severity.OK:
        return {"check": "tls", "available": True, "reason": result.detail, "findings": []}
    return {
        "check": "tls",
        "available": True,
        "reason": result.detail,
        "findings": [
            Finding(
                check="tls",
                severity=result.severity,
                title="certificate problem",
                detail=result.detail,
                evidence=host,
                tool="tls probe",
            )
        ],
    }


# --------------------------------------------------------------------------
# Privacy
# --------------------------------------------------------------------------
def exif_scan(
    directories: list[Path] | None, *, reader: Callable[[Path], dict[str, Any]] | None = None
) -> dict[str, Any]:
    if not directories:
        return _unavailable("privacy", "no public image directory configured")
    present = [directory for directory in directories if Path(directory).is_dir()]
    if not present:
        return _unavailable("privacy", "no public image directory exists on this node")

    def default_reader(path: Path) -> dict[str, Any]:
        try:
            from PIL import Image
        except ImportError:
            return {"error": "Pillow is not installed"}
        try:
            with Image.open(path) as image:
                raw = image.getexif()
                return {int(key): str(value)[:120] for key, value in dict(raw).items()}
        except (OSError, ValueError) as exc:
            return {"error": str(exc)}

    read = reader or default_reader
    findings: list[Finding] = []
    for directory in present:
        for path in sorted(Path(directory).rglob("*")):
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            data = read(path)
            if data.get("error"):
                findings.append(
                    Finding(
                        check="privacy",
                        severity=Severity.WARN,
                        title="image metadata unreadable",
                        detail=str(data["error"]),
                        evidence=str(path),
                        tool="exif",
                    )
                )
                continue
            hits = [label for tag, label in EXIF_PRIVATE.items() if tag in data]
            if hits:
                findings.append(
                    Finding(
                        check="privacy",
                        severity=Severity.CRITICAL,
                        title="public image carries camera metadata",
                        detail=", ".join(hits),
                        evidence=str(path),
                        tool="exif",
                    )
                )
    return {"check": "privacy", "available": True, "reason": "", "findings": findings}


# --------------------------------------------------------------------------
# The sweep
# --------------------------------------------------------------------------
def site_dir(cfg: dict[str, Any]) -> Path | None:
    configured = config_mod.get(cfg, "watchman", "site_cwd")
    if configured:
        return Path(str(configured)).expanduser()
    node = config_mod.get(cfg, "operator", "site", default={}) or {}
    cwd = node.get("cwd")
    return Path(str(cwd)).expanduser() if cwd else None


def public_url(cfg: dict[str, Any]) -> str:
    configured = config_mod.get(cfg, "watchman", "public_url")
    if configured:
        return str(configured).strip()
    return str(config_mod.public_site(cfg, "public_url") or "").strip()


def image_dirs(cfg: dict[str, Any]) -> list[Path]:
    from .exports import resolve_exports_dir

    configured = config_mod.get(cfg, "watchman", "image_dirs", default=[]) or []
    resolved: list[Path] = []
    for entry in configured:
        text = str(entry).replace(os.sep, "/")
        if text.startswith("exports/"):
            resolved.append(resolve_exports_dir(str(config_mod.get(cfg, "storage", "exports_dir") or "")) / text[len("exports/") :])
        else:
            resolved.append(config_mod.REPO_ROOT / text)
    return resolved


def sweep(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    npm: Callable[..., Any] | None = None,
    fetch: Callable[[str], dict[str, str]] | None = None,
    tls: Callable[..., health.Finding] | None = None,
    root: Path | None = None,
    images: list[Path] | None = None,
) -> dict[str, Any]:
    """Every check, its availability, and the findings it produced."""
    moment = now or datetime.now(UTC)
    url = public_url(cfg)
    host = ""
    if url:
        from urllib.parse import urlparse

        host = urlparse(url).hostname or ""
    headers = tuple(
        str(name).lower()
        for name in (config_mod.get(cfg, "watchman", "headers", default=DEFAULT_HEADERS) or [])
    )
    checks = [
        npm_audit(root if root is not None else site_dir(cfg), run=npm),
        query_scan(root if root is not None else site_dir(cfg)),
        header_probe(url or None, required=headers, fetch=fetch),
        tls_probe(host or None, probe=tls),
    ]
    if config_mod.get(cfg, "watchman", "include_exif", default=True):
        checks.append(exif_scan(images if images is not None else image_dirs(cfg)))

    findings = [finding.as_dict() for check in checks for finding in check["findings"]]
    severity = health.worst(
        Severity(entry["severity"]) for entry in findings
    ) if findings else Severity.OK
    return {
        "ok": True,
        "swept_at": moment.isoformat(),
        "worst": severity.value,
        "findings": findings,
        "checks": [
            {
                "check": check["check"],
                "available": check["available"],
                "reason": check["reason"],
                "findings": len(check["findings"]),
            }
            for check in checks
        ],
        "counts": {
            "findings": len(findings),
            "critical": sum(1 for entry in findings if entry["severity"] == "critical"),
            "warn": sum(1 for entry in findings if entry["severity"] == "warn"),
            "unavailable": sum(1 for check in checks if not check["available"]),
        },
    }


def queue_owner(cfg: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Findings become owner items. The queue deduplicates by kind and title."""
    if not config_mod.get(cfg, "watchman", "queue_owner_items", default=True):
        return {"ok": True, "queued": 0, "reason": "watchman.queue_owner_items is false"}
    queued = 0
    for finding in report.get("findings") or []:
        detail = (
            f"{finding['detail']}\n\nEvidence: {finding['evidence']}\n"
            f"Tool: {finding.get('tool') or 'static scan'}\n"
            "No patch is proposed: `gh` is not installed and the gate has no sandbox, "
            "so a generated patch would be unverified. Fix or file it by hand."
        )
        result = needs_owner_mod.record(
            cfg,
            title=f"[{finding['severity']}] {finding['title']}",
            detail=detail,
            kind=f"watchman:{finding['check']}",
            source=str(finding.get("evidence") or "")[:200],
        )
        if result.get("ok") and not result.get("duplicate"):
            queued += 1
    return {"ok": True, "queued": queued, "resolved": reconcile(cfg, report)}


def reconcile(cfg: dict[str, Any], report: dict[str, Any]) -> int:
    """Close open watchman items whose finding no longer reproduces.

    Only for a check that actually ran (`available`): "did not look" must not
    read as "fixed". Without this a false positive stays in the owner's queue,
    and on Telegram, until a person clears it by hand.
    """
    ran = {str(c.get("check")) for c in report.get("checks") or [] if c.get("available")}
    # The queue's own identity for an item: kind and title.
    current = {
        (f"watchman:{f['check']}", f"[{f['severity']}] {f['title']}"[:200])
        for f in report.get("findings") or []
    }
    closed = 0
    for item in needs_owner_mod.open_items(cfg):
        kind = str(item.get("kind") or "")
        if not kind.startswith("watchman:") or kind.removeprefix("watchman:") not in ran:
            continue
        if (kind, str(item.get("title") or "")) not in current:
            if needs_owner_mod.resolve(cfg, str(item["id"])).get("ok"):
                closed += 1
    return closed


def cadence_hours(cfg: dict[str, Any]) -> float:
    return float(config_mod.get(cfg, "watchman", "cadence_hours", default=DEFAULT_CADENCE_HOURS))


def due(state: dict[str, Any] | None, *, cfg: dict[str, Any], now: datetime | None = None) -> bool:
    last = str((state or {}).get("last_swept_at") or "")
    if not last:
        return True
    try:
        when = datetime.fromisoformat(last)
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return ((now or datetime.now(UTC)) - when).total_seconds() >= cadence_hours(cfg) * 3600.0
