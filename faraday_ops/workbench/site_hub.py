"""Website & app hub helpers: inventory, GitHub links, live serve probes, and visual edits."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import sites as sites_mod
from ..control import netinfo as netinfo_mod
from . import gitsafe
from . import preview as preview_mod
from .errors import WorkbenchError

try:
    from .. import orders as _orders_mod
except ImportError:  # excluded in public builds
    _orders_mod = None  # type: ignore[assignment]

MAX_EDIT_HTML_BYTES = 512 * 1024
MAX_EDIT_CSS_BYTES = 256 * 1024
_GITHUB_SSH_RE = re.compile(r"^(?:ssh://)?git@github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)
_STYLESHEET_RE = re.compile(
    r"""<link\b[^>]*\brel\s*=\s*["'][^"']*stylesheet[^"']*["'][^>]*>""",
    re.IGNORECASE,
)
_HREF_RE = re.compile(r"""\bhref\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def _site_id(path: str) -> str:
    return "site-" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]


def _sanitize_remote(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme in ("http", "https") and (parsed.username or parsed.password):
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return urllib.parse.urlunsplit((parsed.scheme, f"{host}{port}", parsed.path, "", ""))
    return text


def normalize_github_url(raw: str) -> str:
    """Turn a GitHub SSH or HTTPS remote URL into a safe `https://github.com/owner/repo` link."""
    text = str(raw or "").strip()
    if not text:
        return ""
    match = _GITHUB_SSH_RE.match(text)
    if match:
        repo_path = match.group(1).strip("/")
    else:
        parsed = urllib.parse.urlsplit(text)
        if parsed.scheme not in ("http", "https"):
            return ""
        if (parsed.hostname or "").lower() != "github.com":
            return ""
        repo_path = parsed.path.strip("/")
        if repo_path.lower().endswith(".git"):
            repo_path = repo_path[:-4]
    parts = [part for part in repo_path.split("/") if part and part not in (".", "..")]
    if len(parts) < 2:
        return ""
    return f"https://github.com/{parts[0]}/{parts[1]}"


def _empty_repo() -> dict[str, Any]:
    return {
        "is_git": False,
        "branch": "",
        "dirty": False,
        "changes": 0,
        "remote_url": "",
        "github_url": "",
    }


def inspect_repo(root: Path) -> dict[str, Any]:
    """Read-only git status and normalized GitHub URL for one project or site folder."""
    if not root.is_dir():
        return _empty_repo()
    status_res = gitsafe.run(
        ["git", *gitsafe.SAFE_OPTIONS, "-C", str(root), "status", "--short", "--branch"],
        root,
    )
    if status_res.returncode != 0:
        return _empty_repo()
    lines = [line for line in (status_res.stdout or "").splitlines() if line.strip()]
    branch = ""
    if lines and lines[0].startswith("##"):
        header = lines[0][2:].strip()
        branch = header.split("...", 1)[0].split(" ", 1)[0]
        lines = lines[1:]
    remote_res = gitsafe.run(
        ["git", *gitsafe.SAFE_OPTIONS, "-C", str(root), "remote", "get-url", "origin"],
        root,
    )
    remote = _sanitize_remote(remote_res.stdout or "") if remote_res.returncode == 0 else ""
    return {
        "is_git": True,
        "branch": branch,
        "dirty": len(lines) > 0,
        "changes": len(lines),
        "remote_url": remote,
        "github_url": normalize_github_url(remote),
    }


def _loopback_health(url: str) -> dict[str, Any] | None:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in ("127.0.0.1", "localhost", "::1"):
        return None
    health_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/api/health", "", ""))
    try:
        req = urllib.request.Request(health_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            if resp.status != 200:
                return None
            raw = resp.read(32768)
            data = json.loads(raw.decode("utf-8", "replace"))
            return data if isinstance(data, dict) else None
    except (OSError, urllib.error.URLError, ValueError):
        return None


def _local_serve_probe(url: str, *, unit_name: str = "", unit_active: str = "") -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url) if url else None
    port = parsed.port if parsed else None
    http = netinfo_mod.http_probe(url, timeout=1.5) if url else {"ok": False, "status": None, "ms": None, "error": ""}
    health = _loopback_health(url) if http.get("ok") else None
    server = health.get("server") if isinstance(health, dict) and isinstance(health.get("server"), dict) else {}
    return {
        "local_url": url,
        "public_url": "",
        "live": bool(http.get("ok")),
        "http_status": http.get("status"),
        "latency_ms": http.get("ms"),
        "error": "" if http.get("ok") else (http.get("error") or ""),
        "unit_name": unit_name,
        "unit_active": unit_active,
        "pid": server.get("pid"),
        "port": port,
        "node_version": server.get("node") or "",
        "started_at": server.get("startedAt"),
        "health_status": (health or {}).get("status") or "",
    }


def _find_local_stylesheet(root: Path, entry: Path, html: str) -> tuple[str, str]:
    base = entry.parent
    for tag in _STYLESHEET_RE.findall(html):
        href_match = _HREF_RE.search(tag)
        if not href_match:
            continue
        target = preview_mod._local(root, base, href_match.group(1))
        if target is not None and target.suffix.lower() == ".css" and target.stat().st_size <= MAX_EDIT_CSS_BYTES:
            rel = target.relative_to(root.resolve()).as_posix()
            return rel, target.read_text(encoding="utf-8", errors="replace")
    fallback = root / "style.css"
    try:
        resolved = fallback.resolve(strict=True)
    except OSError:
        resolved = None
    if resolved is not None and resolved.is_relative_to(root.resolve()) and resolved.is_file():
        return "style.css", resolved.read_text(encoding="utf-8", errors="replace")
    return "", ""


def _allowed_roots_map(
    cfg: dict[str, Any],
    store: Any,
    home: Path,
    discover_fn: Any = None,
) -> dict[str, dict[str, Any]]:
    allowed: dict[str, dict[str, Any]] = {}
    resolved_home = home.resolve()

    def add_candidate(raw_path: str, meta: dict[str, Any]) -> None:
        if not raw_path:
            return
        try:
            candidate = Path(raw_path).expanduser().resolve(strict=False)
        except OSError:
            return
        if not candidate.is_relative_to(resolved_home):
            return
        key = str(candidate)
        if key in allowed:
            for k, v in meta.items():
                if v in ("", None, False):
                    continue
                if k == "name" and allowed[key].get("name"):
                    continue
                allowed[key][k] = v
        else:
            allowed[key] = {"path": key, **meta}

    for row in store.list_projects():
        add_candidate(
            str(row.get("path") or ""),
            {"name": str(row.get("name") or ""), "in_workbench": True, "kind": "app"},
        )
    if callable(discover_fn):
        with contextlib.suppress(Exception):
            for item in (discover_fn() or {}).get("found") or []:
                add_candidate(
                    str(item.get("path") or ""),
                    {"name": str(item.get("name") or ""), "in_workbench": False, "kind": "app"},
                )
    for site_entry in sites_mod.load():
        add_candidate(
            str(site_entry.get("path") or ""),
            {
                "name": str(site_entry.get("name") or ""),
                "kind": "registered-site",
                "port": site_entry.get("port"),
                "unit_name": site_entry.get("unit") or "",
            },
        )
    try:
        site_cfg = config_mod.site_config(cfg)
    except (config_mod.ConfigError, ValueError):
        site_cfg = None
    if site_cfg is not None and site_cfg.cwd:
        add_candidate(
            site_cfg.cwd,
            {
                "name": Path(site_cfg.cwd).expanduser().name or "Hosted Site",
                "kind": "hosted-site",
                "primary": True,
                "url": site_cfg.url,
                "unit_name": site_cfg.unit or "faraday-site.service",
            },
        )
    return allowed


def collect_sites(
    cfg: dict[str, Any],
    store: Any,
    *,
    home: Path,
    discover_fn: Any = None,
    snapshot: dict[str, Any] | None = None,
    probe_http: bool = True,
) -> list[dict[str, Any]]:
    """Collect Websites & Apps with live serve checks, dev-server status, and GitHub links."""
    candidates = _allowed_roots_map(cfg, store, home, discover_fn)
    tunnel_services = (
        ((snapshot or {}).get("network") or {}).get("tunnel") or {}
    ).get("ingress", {}).get("services") or []
    snap_site = (snapshot or {}).get("site") if isinstance((snapshot or {}).get("site"), dict) else None
    public_site_url = str(config_mod.public_site(cfg, "public_url", default="") or "")

    cards: list[dict[str, Any]] = []
    for path_str, meta in candidates.items():
        root = Path(path_str)
        exists = root.is_dir()
        entry_path = preview_mod.find_entry(root) if exists else None
        entry_rel = entry_path.relative_to(root).as_posix() if entry_path is not None else ""
        dev_server = preview_mod.detect_dev_server(root) if exists else None
        repo = inspect_repo(root) if exists else _empty_repo()

        serve: dict[str, Any] = {
            "local_url": "",
            "public_url": "",
            "live": False,
            "http_status": None,
            "latency_ms": None,
            "error": "",
            "unit_name": str(meta.get("unit_name") or ""),
            "unit_active": "",
            "pid": None,
            "port": meta.get("port"),
            "node_version": "",
            "started_at": None,
            "health_status": "",
        }
        if meta.get("primary"):
            local_url = str(meta.get("url") or "")
            if snap_site:
                unit_info = snap_site.get("unit") or {}
                proc_info = snap_site.get("process") or {}
                http_info = snap_site.get("http") or {}
                health = _loopback_health(local_url) if probe_http and http_info.get("ok") else None
                server = health.get("server") if isinstance(health, dict) and isinstance(health.get("server"), dict) else {}
                serve.update(
                    {
                        "local_url": local_url,
                        "public_url": str(snap_site.get("public_url") or public_site_url),
                        "live": bool(http_info.get("ok")),
                        "http_status": http_info.get("status"),
                        "latency_ms": http_info.get("ms"),
                        "error": "" if http_info.get("ok") else (http_info.get("error") or ""),
                        "unit_name": str(unit_info.get("name") or serve["unit_name"]),
                        "unit_active": str(unit_info.get("active") or ""),
                        "pid": server.get("pid") or proc_info.get("pid"),
                        "port": proc_info.get("port"),
                        "node_version": server.get("node") or "",
                        "started_at": server.get("startedAt"),
                        "health_status": (health or {}).get("status") or "",
                    }
                )
            elif probe_http and local_url:
                serve = _local_serve_probe(local_url, unit_name=serve["unit_name"])
                serve["public_url"] = public_site_url
        elif meta.get("port") and probe_http:
            serve = _local_serve_probe(
                f"http://127.0.0.1:{int(meta['port'])}/",
                unit_name=str(meta.get("unit_name") or ""),
            )

        if serve.get("local_url") and tunnel_services and not serve.get("public_url"):
            local_prefix = serve["local_url"].rstrip("/")
            for svc in tunnel_services:
                target = str((svc or {}).get("service") or "").rstrip("/")
                host = str((svc or {}).get("hostname") or "").strip()
                if host and target == local_prefix:
                    serve["public_url"] = f"https://{host}"
                    break

        cards.append(
            {
                "id": _site_id(path_str),
                "name": str(meta.get("name") or root.name or path_str),
                "kind": str(meta.get("kind") or "app"),
                "path": path_str,
                "exists": exists,
                "entry": entry_rel,
                "designable": bool(entry_rel),
                "in_workbench": bool(meta.get("in_workbench")),
                "dev_server": dev_server,
                "repo": repo,
                "serve": serve,
            }
        )
    cards.sort(key=lambda item: (0 if item["serve"]["live"] else 1, 0 if item["in_workbench"] else 1, item["name"].lower()))
    return cards


def _unit_logs(unit_name: str, limit: int = 8) -> list[str]:
    if not unit_name or not shutil.which("journalctl"):
        return []
    try:
        res = subprocess.run(
            ["journalctl", "--user", "-u", unit_name, "-n", str(limit), "--no-pager", "-o", "short-iso"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    return [line.strip() for line in (res.stdout or "").splitlines() if line.strip() and not line.startswith("-- ")][-limit:]


def _collect_orders(cfg: dict[str, Any]) -> dict[str, Any]:
    if _orders_mod is None:
        return {"available": False, "counts": {}, "open_count": 0, "time_to_ship_hours": None, "recent": [], "detail": "orders module not included"}
    try:
        book_path = config_mod.order_book_path(cfg)
    except config_mod.ConfigError as exc:
        return {"available": False, "counts": {}, "open_count": 0, "time_to_ship_hours": None, "recent": [], "detail": str(exc)}
    if not book_path.is_file():
        return {"available": False, "counts": {}, "open_count": 0, "time_to_ship_hours": None, "recent": [], "detail": "no orders recorded yet"}
    try:
        book = _orders_mod.OrderBook(book_path)
        counts = book.counts_by_status()
        open_rows = book.open_orders()
        rows = book.all_orders()[:8]
        recent = [
            {
                "id": str(row.get("order_id") or row.get("id") or ""),
                "status": str(row.get("status") or ""),
                "channel": str(row.get("source") or row.get("channel") or ""),
                "item": str(row.get("summary") or row.get("title") or row.get("item") or ""),
                "total": row.get("total_cents") or row.get("total"),
                "updated_at": str(row.get("updated_at") or row.get("created_at") or ""),
            }
            for row in rows
            if isinstance(row, dict)
        ]
        return {
            "available": True,
            "counts": counts,
            "open_count": len(open_rows),
            "time_to_ship_hours": book.time_to_ship(),
            "recent": recent,
            "detail": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "counts": {}, "open_count": 0, "time_to_ship_hours": None, "recent": [], "detail": str(exc)}


def collect_telemetry(cfg: dict[str, Any], *, snapshot: dict[str, Any] | None = None, include_logs: bool = True) -> dict[str, Any]:
    """Live orders, site activity/serves, and VPN/network telemetry."""
    snap_net = (snapshot or {}).get("network") if isinstance((snapshot or {}).get("network"), dict) else None
    net = snap_net or netinfo_mod.snapshot(cfg)
    snap_site = (snapshot or {}).get("site") if isinstance((snapshot or {}).get("site"), dict) else {}
    unit_info = snap_site.get("unit") if isinstance(snap_site.get("unit"), dict) else {}
    unit_name = str(unit_info.get("name") or "")
    logs = _unit_logs(unit_name) if include_logs and unit_name else []
    listeners = ((net.get("listeners") or {}).get("rows") or [])[:12]
    return {
        "orders": _collect_orders(cfg),
        "activity": {
            "site_url": str(snap_site.get("url") or ""),
            "public_url": str(snap_site.get("public_url") or ""),
            "unit": unit_info,
            "http": snap_site.get("http") or {},
            "public_http": snap_site.get("public_http") or {},
            "netdev": net.get("netdev") or {},
            "recent_logs": logs,
        },
        "network": {
            "tailscale": net.get("tailscale") or {},
            "tunnel": net.get("tunnel") or {},
            "wireguard": net.get("wireguard") or {},
            "listeners": listeners,
        },
    }


def resolve_site_root(
    cfg: dict[str, Any],
    store: Any,
    workspace_service: Any,
    home: Path,
    raw_path: str,
    discover_fn: Any = None,
) -> Path:
    """Resolve a known website/app folder strictly inside `home`."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise WorkbenchError(400, "invalid_project", "project path is required")
    allowed = _allowed_roots_map(cfg, store, home, discover_fn)
    try:
        candidate = Path(raw_path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise WorkbenchError(404, "site_not_found", "site folder was not found") from exc
    resolved_home = home.resolve()
    if not candidate.is_dir() or not candidate.is_relative_to(resolved_home):
        raise WorkbenchError(404, "site_not_found", "site folder is outside allowed workspace")
    if str(candidate) not in allowed:
        if workspace_service is not None:
            try:
                return workspace_service.resolve(str(candidate))
            except Exception as exc:
                raise WorkbenchError(404, "site_not_found", "choose a known website or project") from exc
        raise WorkbenchError(404, "site_not_found", "choose a known website or project")
    return candidate


def _run_git(root: Path, args: list[str]) -> str:
    res = gitsafe.run_git(root, *args, timeout=5)
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def _extract_inlined_css(built: dict[str, Any], fallback_css: str) -> str:
    html = str((built or {}).get("html") or "")
    styles = re.findall(r"<style\b[^>]*>([\s\S]*?)</style>", html, flags=re.IGNORECASE)
    merged = "\n".join(s.strip() for s in styles if s and s.strip())
    return merged or fallback_css


def _ensure_controlled_branch(root: Path, branch_name: str = "faraday/site-studio") -> str:
    if not (root / ".git").exists():
        return ""
    cur = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if not cur:
        return ""
    if cur in {"main", "master"}:
        exists = gitsafe.run_git(root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}", timeout=5).returncode == 0
        cmd = ["checkout", branch_name] if exists else ["checkout", "-b", branch_name]
        res = gitsafe.run(["git", *gitsafe.SAFE_OPTIONS, "-C", str(root), *cmd], root, timeout=10, write=True)
        if res.returncode == 0:
            return branch_name
    return cur


def _run_background_site_checks(root: Path, html_raw: str, css_raw: str | None = None) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    has_html = bool(html_raw.strip())
    balanced_script = html_raw.lower().count("<script") == html_raw.lower().count("</script>")
    checks.append({
        "name": "HTML structure",
        "ok": has_html and balanced_script,
        "detail": "Valid markup" if (has_html and balanced_script) else "Unbalanced <script> tags or empty HTML",
    })
    if isinstance(css_raw, str) and css_raw.strip():
        balanced_css = css_raw.count("{") == css_raw.count("}")
        checks.append({
            "name": "CSS syntax",
            "ok": balanced_css,
            "detail": "Braces balanced" if balanced_css else "Unbalanced { } in stylesheet",
        })
    pkg_file = root / "package.json"
    if pkg_file.is_file():
        with contextlib.suppress(Exception):
            pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else {}
            if isinstance(scripts, dict) and "test" in scripts and shutil.which("npm"):
                res = subprocess.run(
                    ["npm", "test", "--silent"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                checks.append({
                    "name": "Project test suite",
                    "ok": res.returncode == 0,
                    "detail": "Passed" if res.returncode == 0 else f"Exited {res.returncode}",
                })
    return checks


def read_site_page(
    cfg: dict[str, Any],
    store: Any,
    workspace_service: Any,
    home: Path,
    raw_project: str,
    discover_fn: Any = None,
    root_override: Path | None = None,
) -> dict[str, Any]:
    """Read editable HTML and CSS source + built preview for a website or app."""
    root = root_override or resolve_site_root(cfg, store, workspace_service, home, raw_project, discover_fn)
    entry = preview_mod.find_entry(root)
    built = preview_mod.build(root)
    if entry is None:
        return {
            "ok": True,
            "found": False,
            "project": str(root),
            "name": root.name,
            "entry": "",
            "html": "",
            "css_file": "",
            "css": "",
            "dev_server": built.get("dev_server"),
            "preview": built,
        }
    if entry.stat().st_size > MAX_EDIT_HTML_BYTES:
        raise WorkbenchError(413, "site_file_too_large", "HTML entry file exceeds 512 KiB editor limit")
    html_text = entry.read_text(encoding="utf-8", errors="replace")
    css_rel, css_text = _find_local_stylesheet(root, entry, html_text)
    inlined_css = _extract_inlined_css(built, css_text)
    branch = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"]) if (root / ".git").exists() else ""
    return {
        "ok": True,
        "found": True,
        "project": str(root),
        "name": root.name,
        "entry": entry.relative_to(root).as_posix(),
        "html": html_text,
        "css_file": css_rel,
        "css": css_text,
        "inlined_css": inlined_css,
        "branch": branch,
        "dev_server": built.get("dev_server"),
        "preview": built,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _contained_file(root: Path, rel_path: str, suffixes: tuple[str, ...]) -> Path:
    raw = str(rel_path or "").strip().replace("\\", "/")
    rel = Path(raw)
    if not raw or rel.is_absolute() or ".." in rel.parts:
        raise WorkbenchError(400, "invalid_file", "file path must stay inside the site folder")
    if rel.suffix.lower() not in suffixes:
        raise WorkbenchError(400, "invalid_file_type", f"file must end with {', '.join(suffixes)}")
    target = (root / rel).resolve(strict=False)
    if not target.is_relative_to(root):
        raise WorkbenchError(400, "invalid_file", "file path must stay inside the site folder")
    if target.is_symlink():
        raise WorkbenchError(400, "invalid_file", "symlinks cannot be edited directly")
    return target


def save_site_page(
    cfg: dict[str, Any],
    store: Any,
    workspace_service: Any,
    home: Path,
    body: dict[str, Any],
    discover_fn: Any = None,
    root_override: Path | None = None,
) -> dict[str, Any]:
    """Save visual/code edits to a site's HTML (and optional stylesheet) safely inside its folder.

    `root_override` is the site's staging folder: the edit lands there, on its own branch, and the
    controlled-branch checkout of the live folder is skipped.
    """
    if not isinstance(body, dict):
        raise WorkbenchError(400, "invalid_body", "send a JSON object")
    root = root_override or resolve_site_root(
        cfg, store, workspace_service, home, str(body.get("project") or ""), discover_fn
    )
    html_raw = body.get("html")
    if not isinstance(html_raw, str) or len(html_raw.encode("utf-8")) > MAX_EDIT_HTML_BYTES:
        raise WorkbenchError(400, "invalid_html", "html must be a string up to 512 KiB")
    entry_rel = str(body.get("entry") or "").strip() or "index.html"
    entry_target = _contained_file(root, entry_rel, (".html", ".htm"))
    controlled = body.get("controlled_branch", True) is not False and root_override is None
    branch = _ensure_controlled_branch(root) if controlled else (
        _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"]) if (root / ".git").exists() else ""
    )
    _atomic_write_text(entry_target, html_raw)
    saved_files = [entry_target.relative_to(root).as_posix()]

    css_rel = str(body.get("css_file") or "").strip()
    css_raw = body.get("css")
    if css_rel and isinstance(css_raw, str):
        if len(css_raw.encode("utf-8")) > MAX_EDIT_CSS_BYTES:
            raise WorkbenchError(400, "invalid_css", "css must stay under 256 KiB")
        css_target = _contained_file(root, css_rel, (".css",))
        _atomic_write_text(css_target, css_raw)
        saved_files.append(css_target.relative_to(root).as_posix())

    checks = _run_background_site_checks(root, html_raw, css_raw if isinstance(css_raw, str) else None)
    all_passed = all(c.get("ok") for c in checks)
    built = preview_mod.build(root)
    return {
        "ok": True,
        "project": str(root),
        "entry": entry_target.relative_to(root).as_posix(),
        "saved_files": saved_files,
        "saved_bytes": len(html_raw.encode("utf-8")),
        "branch": branch,
        "checks": checks,
        "all_passed": all_passed,
        "preview": built,
    }


def open_site_project(
    cfg: dict[str, Any],
    store: Any,
    workspace_service: Any,
    home: Path,
    body: dict[str, Any],
    discover_fn: Any = None,
) -> dict[str, Any]:
    """Register a known site folder in the workbench so prompts can edit it directly."""
    if not isinstance(body, dict):
        raise WorkbenchError(400, "invalid_body", "send a JSON object")
    root = resolve_site_root(
        cfg, store, workspace_service, home, str(body.get("project") or body.get("path") or ""), discover_fn
    )
    if workspace_service is not None:
        workspace_service.add_extra_root(root)
    name = str(body.get("name") or root.name or str(root)).strip()[:80]
    store.add_project(str(root), name)
    return {"ok": True, "project": str(root), "name": name}
