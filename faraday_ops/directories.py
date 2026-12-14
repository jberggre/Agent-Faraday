"""What the add-on directories of other tools offer: Claude's, Copilot's and Gemini's.

Read only when the owner presses, into one dated copy. Everything in it was written by strangers: it is cleaned
and bounded here, shown as "Not checked by Faraday", and is data wherever it is used.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import paths

TIMEOUT_S = 20.0
MAX_BYTES = 8_000_000
MAX_ENTRIES = 10_000
COMMIT = re.compile(r"[0-9a-f]{40}")
ORDER = ("claude", "copilot", "gemini")
NAMES = {"claude": "Claude's", "copilot": "Copilot's", "gemini": "Gemini's"}
HOSTS = ("api.github.com", "raw.githubusercontent.com", "geminicli.com")
_GITHUB = {
    "claude": ("anthropics/claude-plugins-official", ".claude-plugin/marketplace.json"),
    "copilot": ("github/awesome-copilot", ".github/plugin/marketplace.json"),
}
_GEMINI = "https://geminicli.com/extensions.json"
_LICENSES = {"mit": "MIT", "apache-2.0": "Apache-2.0", "isc": "ISC", "bsd-2-clause": "BSD-2-Clause", "bsd-3-clause": "BSD-3-Clause"}
_LOCK = threading.Lock()

Fetch = Callable[..., bytes]


class DirectoryError(RuntimeError):
    """Why a directory could not be read, in words for the owner."""


# -- fetching ---------------------------------------------------------------------------------
class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = urllib.parse.urlsplit(newurl)
        if new.scheme != "https" or new.hostname != urllib.parse.urlsplit(req.full_url).hostname:
            raise DirectoryError("it sent us to another address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, *, accept: str = "application/json") -> bytes:
    """One https address of the three hosts. No cookies, no sign-in, no other host, at most MAX_BYTES."""
    where = urllib.parse.urlsplit(url)
    if where.scheme != "https" or where.hostname not in HOSTS:
        raise DirectoryError("that address is not one of the directories")
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "faraday-directories"})
    try:
        with urllib.request.build_opener(_SameHost()).open(request, timeout=TIMEOUT_S) as response:
            stop = time.monotonic() + TIMEOUT_S
            chunks = []
            size = 0
            while size <= MAX_BYTES and (chunk := response.read1(65_536)):
                chunks.append(chunk)
                size += len(chunk)
                if time.monotonic() > stop:  # a little at a time must not hold this for ever
                    raise DirectoryError("it did not answer in time")
            data = b"".join(chunks)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise DirectoryError(f"it answered {exc.code}") from exc
    except TimeoutError as exc:
        raise DirectoryError("it did not answer in time") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise DirectoryError(f"it could not be reached ({type(exc).__name__})") from exc
    if len(data) > MAX_BYTES:
        raise DirectoryError("its list is larger than is read")
    return data


# -- one shape --------------------------------------------------------------------------------
def clean(value: object, limit: int) -> str:
    """Text on one line, without control, formatting or private characters."""
    if not isinstance(value, str):
        return ""
    kept = "".join(" " if char in "\t\r\n" else char for char in value[: limit * 8]
                   if char in "\t\r\n" or unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    text = " ".join(kept.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def repository(value: object) -> str:
    """`https://host/owner/name`, or '' for anything else."""
    if not isinstance(value, str) or len(value) > 300:
        return ""
    try:
        where = urllib.parse.urlsplit(value.strip())
        port = where.port
    except ValueError:
        return ""
    host = (where.hostname or "").lower()
    parts = [part for part in where.path.split("/") if part]
    if where.scheme != "https" or where.username or where.password or port or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        return ""
    if len(parts) < 2 or host.replace(".", "").isdigit():
        return ""
    owner, name = parts[0], parts[1].removesuffix(".git")
    if not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", part) for part in (owner, name)):
        return ""
    return f"https://{host}/{owner}/{name}"


def folder(value: object) -> str | None:
    """A folder inside a repository ('' is its top), or None when it is not one."""
    if value in (None, "", ".", "./"):
        return ""
    if not isinstance(value, str) or len(value) > 300:
        return None
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if value.startswith("/") or any(not re.fullmatch(r"[A-Za-z0-9_@+][A-Za-z0-9 _@+.-]*|\.[A-Za-z][A-Za-z0-9_-]*", p) for p in parts):
        return None
    return None if any(part in ("..", ".git") for part in parts) else "/".join(parts)


def _commit(value: object) -> str:
    return value if isinstance(value, str) and COMMIT.fullmatch(value) else ""


def _license(value: object) -> str:
    text = clean(value, 40)
    return _LICENSES.get(text.casefold(), text)


def _entry(name: object, summary: object, publisher: object, license_: object, repo: str, commit: str, path: str,
           parts: dict[str, Any] | None = None) -> dict[str, Any] | None:
    label = clean(name, 80)
    if not label or not repo:
        return None
    return {
        "name": label, "summary": clean(summary, 400), "publisher": clean(publisher, 80) or repo.split("/")[3],
        "license": _license(license_), "repository": repo, "commit": commit, "path": path,
        "parts": {"connections": None, "skills": None, "hooks": None, **(parts or {})},
    }


def _plugin_list(data: object, home: str, commit: str) -> list[dict[str, Any]]:
    rows = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise DirectoryError("its list has changed its form")
    out = []
    for row in rows[:MAX_ENTRIES]:
        if not isinstance(row, dict):
            continue
        source, author = row.get("source"), row.get("author")
        publisher = author.get("name") if isinstance(author, dict) else author
        if isinstance(source, str):  # in the directory's own repository
            repo, sha, path = home, commit, folder(source)
        elif isinstance(source, dict):
            repo = repository(source.get("url")) or (
                repository(f"https://github.com/{source['repo']}") if isinstance(source.get("repo"), str) else "")
            sha, path = _commit(source.get("sha")), folder(source.get("path"))
            if not repo:  # such as a command to run: it is listed and cannot be fetched
                repo, sha, path = repository(row.get("repository")) or repository(row.get("homepage")), "", ""
        else:
            continue
        if path is None:
            path, sha = "", ""
        found = _entry(row.get("displayName") or row.get("name"), row.get("description"), publisher, row.get("license"),
                       repo, sha, path, {"skills": True} if row.get("skills") else None)
        if found:
            out.append(found)
    return out


def _gemini(data: object) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise DirectoryError("its list has changed its form")
    out = []
    for row in data[:MAX_ENTRIES]:
        if not isinstance(row, dict):
            continue
        full = row.get("fullName") if isinstance(row.get("fullName"), str) else ""
        found = _entry(
            row.get("extensionName") or full.rpartition("/")[2], row.get("extensionDescription") or row.get("repoDescription"), full.split("/")[0],
            row.get("licenseKey"), repository(row.get("url")), "", "",
            {"connections": row.get("hasMCP") if isinstance(row.get("hasMCP"), bool) else None,
             "skills": row.get("hasSkills") if isinstance(row.get("hasSkills"), bool) else None,
             "hooks": row.get("hasHooks") if isinstance(row.get("hasHooks"), bool) else None})
        if found:
            out.append(found)
    return out


def _read_one(which: str, get: Fetch) -> tuple[str, list[dict[str, Any]]]:
    commit = ""
    if which in _GITHUB:
        repo, path = _GITHUB[which]
        commit = get(f"https://api.github.com/repos/{repo}/commits/HEAD", accept="application/vnd.github.sha").decode("ascii", "replace").strip()
        if not COMMIT.fullmatch(commit):
            raise DirectoryError("its version could not be read")
        raw = get(f"https://raw.githubusercontent.com/{repo}/{commit}/{path}")
    else:
        raw = get(_GEMINI)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise DirectoryError("its list could not be understood") from exc
    entries = _plugin_list(data, f"https://github.com/{_GITHUB[which][0]}", commit) if which in _GITHUB else _gemini(data)
    if not entries:
        raise DirectoryError("its list has changed its form")
    return commit, entries


# -- the dated copy ---------------------------------------------------------------------------
def copy_path() -> Path:
    return paths.home() / "directories.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(copy_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    found = data.get("directories") if isinstance(data, dict) else None
    out: dict[str, Any] = {}
    for which, held in found.items() if isinstance(found, dict) else ():
        if which in ORDER and isinstance(held, dict):
            rows, failed = held.get("entries"), held.get("failed")
            out[which] = {**held, "entries": rows if isinstance(rows, list) else [], "failed": failed if isinstance(failed, dict) else {}}
    return out


def _save(data: dict[str, Any]) -> None:
    target = copy_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".directories-", dir=target.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"directories": data}, handle, ensure_ascii=False)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def refresh(get: Fetch = fetch) -> dict[str, Any]:
    """Ask the directories now. One that cannot be read keeps its old copy and says why."""
    import fcntl
    target = copy_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(target.with_suffix(".lock"), "a", encoding="utf-8") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        data = _load()
        for which in ORDER:
            now = datetime.now(UTC).isoformat(timespec="seconds")
            try:
                commit, entries = _read_one(which, get)
            except DirectoryError as exc:
                data[which] = {**data.get(which, {}), "failed": {"at": now, "why": str(exc)}}
                continue
            data[which] = {"at": now, "commit": commit, "entries": entries, "failed": {}}
        _save(data)
    return status()


def status() -> dict[str, Any]:
    """How old each copy is and what failed. Asks nobody."""
    data = _load()
    return {
        "hosts": list(HOSTS),
        "directories": [
            {"id": which, "name": NAMES[which], "at": str(data.get(which, {}).get("at") or ""),
             "count": len(data.get(which, {}).get("entries") or []),
             "failed": str((data.get(which, {}).get("failed") or {}).get("why") or "")}
            for which in ORDER
        ],
    }


def read() -> dict[str, dict[str, Any]]:
    """Every add-on by key: the same repository and folder in several directories is one. Asks nobody."""
    out: dict[str, dict[str, Any]] = {}
    for which, held in sorted(_load().items(), key=lambda item: ORDER.index(item[0])):
        for row in held.get("entries") or []:
            if not isinstance(row, dict):
                continue
            # The copy is a file on disk: it is checked again, not trusted.
            repo, path = repository(row.get("repository")), folder(row.get("path"))
            parts = row.get("parts") if isinstance(row.get("parts"), dict) else {}
            found = _entry(row.get("name"), row.get("summary"), row.get("publisher"), row.get("license"), repo,
                           _commit(row.get("commit")), path or "",
                           {k: v for k, v in parts.items() if k in ("connections", "skills", "hooks") and isinstance(v, bool)})
            if found is None or path is None:
                continue
            key = f"{repo.lower()}#{path}"
            known = out.get(key)
            if known is None:
                out[key] = {"key": key, **found, "in": [which]}
                continue
            if which not in known["in"]:
                known["in"].append(which)
            for field in ("license", "commit", "summary"):
                known[field] = known[field] or found[field]
            for part, value in found["parts"].items():
                known["parts"][part] = known["parts"][part] if known["parts"][part] is not None else value
    return out


def search(words: str = "", *, limit: int = 60, browse: bool = False, source: str = "") -> list[dict[str, Any]]:
    """Add-ons whose name, summary, publisher or address has every word. Asks nobody."""
    wanted = [word for word in re.split(r"\s+", str(words or "").casefold()) if word][:10]
    src = str(source or "").strip().casefold()
    if not wanted and not browse:
        return []
    hits = []
    for row in read().values():
        if src and src not in [s.casefold() for s in (row.get("in") or [])]:
            continue
        text = f"{row['name']} {row['summary']} {row['publisher']} {row['repository']} {row['path']}".casefold()
        if all(word in text for word in wanted):
            name = row["name"].casefold()
            name_miss = False if not wanted else not all(word in name for word in wanted)
            hits.append((name_miss, -len(row["in"]), name, row))
    hits.sort(key=lambda hit: (hit[0], hit[1], hit[2], hit[3]["key"]))
    return [hit[3] for hit in hits[: max(0, min(200, int(limit)))]]
