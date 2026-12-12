"""Fetch one add-on at one full commit and take it apart, without running any of it.

Git brings the objects; the files are then written one by one from them, so there is no checkout and with it no
hook, filter, submodule or link. Only connections with a fixed version and skills come out. Installing turns
nothing on and starts nothing.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

try:
    import resource
except ImportError:
    resource = None  # type: ignore[assignment]

from . import connectors, directories, licenses, market, paths
from .workbench import gitsafe
from .workbench.procs import stop_process_group

HOSTS = frozenset({"github.com", "gitlab.com", "codeberg.org", "bitbucket.org"})
OPEN = connectors.LICENSES
MAX_FILES = 2500
MAX_SKILLS = 100
MAX_TOTAL = 20_000_000
MAX_ONE = 5_000_000
MAX_LIST = 2_000_000  # git's lists of names
MAX_PACK = 200_000_000  # what git may write while it fetches
FETCH_S = 90.0
READ_S = 30.0
WRITE_S = 90.0  # all of its files together
MANIFEST = "faraday-fetched.json"
_PACKAGE = re.compile(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*@\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")
_UVX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:==|@)\d+\.\d+\.\d+(?:[A-Za-z0-9.+-]*)")
_PLAIN_OPTIONS = frozenset({"--stdio", "--transport"})
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._,-]{0,80}")
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class PartsError(RuntimeError):
    """Why an add-on cannot be fetched or used, in words for the owner."""


def _environment(home: Path) -> dict[str, str]:
    """No key, no sign-in helper, no netrc: the home git sees is empty."""
    env = gitsafe.base_env({"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"})
    return {
        **env, "HOME": str(home), "XDG_CONFIG_HOME": str(home), "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false",
        "GIT_ALLOW_PROTOCOL": "https", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_PROTOCOL_FROM_USER": "0",
    }


def _limits() -> None:
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PACK, MAX_PACK))


def _git(store: Path, *args: str, env: dict[str, str], timeout: float = READ_S, limit: int = MAX_LIST) -> bytes:
    """git's answer, refused when it is longer than `limit` or later than `timeout`."""
    argv = [
        "git", *gitsafe.SAFE_OPTIONS, "-c", "credential.helper=", "-c", "http.followRedirects=false",
        "-c", "fetch.fsckObjects=true", "-c", "gc.auto=0", "-C", str(store), *args,
    ]
    late = threading.Event()
    try:
        with tempfile.TemporaryFile() as errors, subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, env=env, preexec_fn=_limits,
            start_new_session=True,
        ) as process:
            def stop() -> None:
                late.set()
                stop_process_group(process)

            timer = threading.Timer(timeout, stop)
            timer.start()
            try:
                assert process.stdout is not None
                out = process.stdout.read(limit + 1)
                if len(out) > limit:
                    stop_process_group(process)
                process.wait()
            finally:
                timer.cancel()
                stop_process_group(process)
            errors.seek(0)
            said = errors.read(20_000)[-300:]
    except (OSError, subprocess.SubprocessError) as exc:
        raise PartsError(f"git could not be run ({type(exc).__name__})") from exc
    if late.is_set():
        raise PartsError("it took too long to fetch")
    if len(out) > limit:
        raise PartsError("it holds more than Faraday reads")
    if process.returncode != 0:
        raise PartsError("git could not read it: " + directories.clean(said.decode("utf-8", "replace"), 200))
    return out


def _wanted(entry: dict[str, Any]) -> tuple[str, str, str]:
    repo = directories.repository(entry.get("repository"))
    path = directories.folder(entry.get("path"))
    commit = entry.get("commit")
    if not repo or urllib.parse.urlsplit(repo).hostname not in HOSTS:
        raise PartsError("its repository is not one Faraday fetches from")
    if path is None:
        raise PartsError("its folder is not inside its repository")
    if not isinstance(commit, str) or not directories.COMMIT.fullmatch(commit):
        raise PartsError("it has no fixed version, so Faraday cannot fetch it")
    return repo, path, commit


def place(entry: dict[str, Any]) -> Path:
    """Where this add-on's files are kept once fetched."""
    repo, path, commit = _wanted(entry)
    return paths.home() / "fetched" / f"{commit}-{hashlib.sha256(f'{repo.lower()}#{path}'.encode()).hexdigest()[:16]}"


def _good_name(name: str) -> bool:
    parts = name.split("/")
    return bool(name) and len(name) <= 240 and "\\" not in name and not any(
        part in ("", ".", "..") or part.lower() == ".git" or any(ord(char) < 32 or ord(char) == 127 for char in part)
        or len(part.encode("utf-8", "surrogateescape")) > 200 for part in parts)


def _tree(store: Path, commit: str, path: str, env: dict[str, str]) -> tuple[dict[str, tuple[str, int]], list[str], list[str]]:
    """({name: (object, size)}, what was left out, license files at the repository's top)."""
    out: dict[str, tuple[str, int]] = {}
    left: list[str] = []
    prefix = f"{path}/" if path else ""
    listed = _git(store, "ls-tree", "-r", "-l", "-z", "--full-tree", commit, *(["--", path] if path else []), env=env)
    for row in listed.split(b"\0"):
        if not row:
            continue
        head, _, raw = row.partition(b"\t")
        mode, kind, sha, size = head.decode("ascii").split()
        try:
            name = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PartsError("it has a file name that is not text") from exc
        if not name.startswith(prefix):
            continue
        name = name[len(prefix):]
        if not _good_name(name):
            raise PartsError("it has a file name that is not safe to write")
        if kind != "blob" or mode == "120000":
            if len(left) >= MAX_FILES:
                raise PartsError("it has too many links or other repositories")
            left.append(name)
            continue
        out[name] = (sha, int(size))
        if len(out) > MAX_FILES:
            raise PartsError(f"it has more than {MAX_FILES} files")
    if not out:
        raise PartsError("there is nothing in that folder at that version")
    if any(size > MAX_ONE for _sha, size in out.values()) or sum(size for _sha, size in out.values()) > MAX_TOTAL:
        raise PartsError(f"it is larger than {MAX_TOTAL // 1_000_000} MB, or one of its files is larger than {MAX_ONE // 1_000_000} MB")
    folded: set[str] = set()
    every = {"/".join(name.split("/")[: n + 1]) for name in out for n in range(name.count("/") + 1)}
    for name in every:
        if name.casefold() in folded:
            raise PartsError("it has two names that differ only by capital letters")
        folded.add(name.casefold())
    top = [
        row.split("\t", 1)[1] for row in _git(store, "ls-tree", "--full-tree", commit, env=env).decode("utf-8", "replace").splitlines()
        if "\t" in row and row.startswith("100") and re.fullmatch(r"(?i)(licen[cs]e|copying)([.-][\w.-]+)?", row.split("\t", 1)[1])
    ]
    if len(top) > 6:
        raise PartsError("it has more license files than Faraday reads")
    return out, left, top


def _blob(store: Path, sha: str, env: dict[str, str]) -> bytes:
    return _git(store, "cat-file", "blob", sha, env=env, limit=MAX_ONE)


@contextlib.contextmanager
def _alone() -> Iterator[None]:
    import fcntl
    folder = paths.home() / "fetched"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    with open(folder / ".lock", "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def _digest(folder: Path) -> str:
    return market._hash_tree(folder, exclude=frozenset({MANIFEST}))


def _kept(folder: Path) -> dict[str, Any] | None:
    """The record of a fetched add-on whose files are still exactly what was fetched."""
    if folder.is_symlink() or not folder.is_dir():
        return None
    try:
        record = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        same = isinstance(record, dict) and record.get("sha256") == _digest(folder)
    except (OSError, ValueError, RecursionError):  # also when it is being replaced just now
        return None
    return record if same else None


def fetch(entry: dict[str, Any], *, remote: str | None = None, protocol: str = "https") -> Path:
    """The add-on's files at exactly its commit. `remote` and `protocol` are for tests only."""
    repo, path, commit = _wanted(entry)
    target = place(entry)
    with _alone():
        if _kept(target) is not None:
            return target
        work = Path(tempfile.mkdtemp(prefix=".new-", dir=target.parent))
        try:
            store, home, files = work / "store", work / "home", work / "files"
            for folder in (store, home, files):
                folder.mkdir(mode=0o700)
            env = {**_environment(home), "GIT_ALLOW_PROTOCOL": protocol}
            _git(store, "init", "--quiet", "--bare", "--template=", env=env)
            _git(store, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                 "--", remote or f"{repo}.git", commit, env=env, timeout=FETCH_S)
            if _git(store, "rev-parse", "--verify", f"{commit}^{{commit}}", env=env).decode().strip() != commit:
                raise PartsError("what came back is not that version")
            tree, left, top = _tree(store, commit, path, env)
            stop = time.monotonic() + WRITE_S
            for name, (sha, size) in tree.items():
                if time.monotonic() > stop:
                    raise PartsError("it took too long to read")
                data = _blob(store, sha, env)
                if len(data) != size:
                    raise PartsError("a file is not the size it was said to be")
                if data.startswith(b"version https://git-lfs.github.com/spec/"):
                    left.append(name)
                    continue
                file = files / name
                file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as handle:
                    handle.write(data)
            texts = [_git(store, "show", "--no-textconv", f"{commit}:{name}", env=env, limit=licenses.MAX_CHARS * 4) for name in top]
            record = {
                "repository": repo, "path": path, "commit": commit, "left_out": sorted(left)[:MAX_FILES],
                "license": _license(files, texts), "sha256": _digest(files),
            }
            (files / MANIFEST).write_text(json.dumps(record), encoding="utf-8")
            os.chmod(files / MANIFEST, 0o600)
            if target.is_symlink() or target.is_file():
                target.unlink()
            elif target.exists():  # changed since it was fetched, so it is not used
                os.rename(target, work / "old")
            os.rename(files, target)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return target


# -- reading ----------------------------------------------------------------------------------
def _license(files: Path, top: list[bytes]) -> str:
    """The add-on's own license file, or else its repository's. One that is not known counts as closed."""
    own = [path.read_bytes() for path in sorted(files.iterdir())
           if path.is_file() and re.fullmatch(r"(?i)(licen[cs]e|copying)([.-][\w.-]+)?", path.name)]
    found = {licenses.name(data.decode("utf-8", "replace")) for data in (own or top)}
    return found.pop() if len(found) == 1 else ""


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() and path.stat().st_size < 500_000 else {}
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _public(url: str) -> bool:
    """A plain https address with a public name: no number, no port trick, nothing of this computer or network."""
    try:
        where = urllib.parse.urlsplit(url)
        host, port = (where.hostname or "").rstrip(".").lower(), where.port
    except ValueError:
        return False
    labels = host.split(".")
    return (
        where.scheme == "https" and port in (None, 443) and not where.username and not where.password
        and len(labels) >= 2 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        and not labels[-1].isdigit() and not re.fullmatch(r"0x[0-9a-f]+", labels[-1])
        and labels[-1] not in ("local", "localhost", "internal", "lan", "home", "corp", "intranet", "private", "test", "invalid", "example", "onion")
        and not host.endswith((".home.arpa", ".in-addr.arpa"))
    )


def _connection(name: str, row: Any) -> tuple[dict[str, Any] | None, str]:
    """(what to hand to `connectors.add`, '') or (None, why it is left out)."""
    if not isinstance(row, dict):
        return None, "it is not written as a connection"
    env = row.get("env") or {}
    if not isinstance(env, dict):
        return None, "its variables cannot be read"
    needs: list[str] = []
    for key, value in env.items():
        if not isinstance(key, str) or not isinstance(value, str) or (value and not _VARIABLE.fullmatch(value)):
            return None, "it carries a value written in it, which may be a key"
        if value and _VARIABLE.fullmatch(value)[1] != key:
            return None, "it renames a variable"
        needs.append(key)
    url = row.get("url") or row.get("httpUrl") or row.get("serverUrl")
    made: dict[str, Any]
    if url is not None:
        if row.get("headers"):
            return None, "it sends a header, such as a key"
        if row.get("type") not in (None, "http", "streamable-http") or not isinstance(url, str) or "$" in url:
            return None, "its address is not a plain one"
        if not _public(url):
            return None, "its address is not a public https one"
        made = {"name": name, "url": url, "needs": needs}
    else:
        command, args = row.get("command"), row.get("args") or []
        if not isinstance(command, str) or not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            return None, "its command cannot be read"
        if "$" in command or any("$" in arg for arg in args):
            return None, "it runs something from its own folder"
        if command not in ("npx", "uvx"):
            return None, "it runs a program other than npx or uvx"
        rest = [arg for arg in args if arg not in ("-y", "--yes", "-q", "--quiet")] if command == "npx" else list(args)
        pattern = _PACKAGE if command == "npx" else _UVX
        if not rest or not pattern.fullmatch(rest[0]):
            return None, "its version is not fixed"
        if command == "uvx":
            rest[0] = rest[0].replace("==", "@")  # the same thing to uvx, and not mistaken for NAME=value
        # After the package, an option can ask for another package, another place to get it from or a shell line,
        # in many spellings. Only plain words and the usual way to say "talk over the pipe" are taken.
        if any(arg not in _PLAIN_OPTIONS and not _WORD.fullmatch(arg) for arg in rest[1:]):
            return None, "it passes options Faraday cannot vouch for"
        made = {"name": name, "command": command, "args": (["-y"] if command == "npx" else []) + rest, "needs": needs}
    try:
        connectors._clean_entry(**made)
    except connectors.ConnectorError as exc:
        return None, directories.clean(str(exc), 160)
    return made, ""


def parts(folder: Path) -> dict[str, Any]:
    """What can be used from a fetched add-on, what cannot and why. Reads only."""
    record = _kept(folder)
    if record is None:
        raise PartsError("its files are not the ones that were fetched")
    out: dict[str, Any] = {"connections": [], "skills": [], "instructions": [], "left_out": [], "license": str(record.get("license") or "")}

    def leave(what: object, why: str) -> None:
        if len(out["left_out"]) < 100:
            out["left_out"].append({"what": directories.clean(what, 120) or "a part", "why": why})

    plugin = _json(folder / ".claude-plugin" / "plugin.json") or _json(folder / "plugin.json")
    extension = _json(folder / "gemini-extension.json")
    servers: dict[str, Any] = {}
    mcp = _json(folder / ".mcp.json")
    for source in (mcp.get("mcpServers", mcp if "mcpServers" not in mcp else {}), plugin.get("mcpServers"), extension.get("mcpServers")):
        if isinstance(source, dict):
            for name, row in source.items():
                servers.setdefault(str(name), row)
        elif isinstance(source, str) and source.removeprefix("./") != ".mcp.json":
            leave(f"connections in {source}", "they are kept in a file of their own place")
    for name, row in list(servers.items())[:40]:
        label = directories.clean(name, 60)
        made, why = _connection(label, row)
        if made is None:
            leave(f"connection {label}", why)
        else:
            out["connections"].append(made)

    skills = folder / "skills"
    each = [path for path in sorted(skills.iterdir()) if path.is_dir()] if skills.is_dir() else []
    if len(each) > MAX_SKILLS:
        leave(f"{len(each) - MAX_SKILLS} more skills", f"only the first {MAX_SKILLS} are read")
    for path in each[:MAX_SKILLS]:
        found = market._inspect(path, "fetched")
        if found["ok"]:
            out["skills"].append({"name": found["name"], "description": directories.clean(found["description"], 400),
                                  "warnings": [directories.clean(w, 200) for w in found["warnings"]][:20], "has_scripts": found["has_scripts"]})
        else:
            leave(f"skill {path.name}", directories.clean(found["reason"], 160))

    for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
        if (folder / name).is_file():
            out["instructions"].append(name)
            leave(name, "instructions are not added to other tools")
    for what, why, there in (
        ("hooks", "commands that run by themselves are not shared", [folder / "hooks", folder / "hooks.json"]),
        ("commands", "a tool's own commands work only there", [folder / "commands"]),
        ("agents", "a tool's own agents work only there", [folder / "agents"]),
        ("language servers", "language servers are not shared", [folder / ".lsp.json"]),
    ):
        key = {"language servers": "lspServers"}.get(what, what)
        if any(path.exists() for path in there) or plugin.get(key) or extension.get(key):
            leave(what, why)
    for name in record.get("left_out") or []:
        leave(name, "a link, another repository or a large-file pointer")
    return out


# -- installing -------------------------------------------------------------------------------
def install(entry: dict[str, Any], chosen: dict[str, Any]) -> dict[str, Any]:
    """Add the chosen connections and skills, all turned off. The same ones a second time change nothing."""
    folder = place(entry)
    found = parts(folder)
    if found["license"] not in OPEN:
        raise PartsError("its license is not one of the open ones, so Faraday does not install it")
    wanted = {kind: [str(name) for name in chosen.get(kind) or []] if isinstance(chosen.get(kind), list) else [] for kind in ("connections", "skills")}
    known = {"connections": {row["name"] for row in found["connections"]}, "skills": {row["name"] for row in found["skills"]}}
    for kind, names in wanted.items():
        if set(names) - known[kind]:
            raise PartsError("what was chosen is not in this add-on")
    if not any(wanted.values()):
        raise PartsError("nothing was chosen")
    results = []
    for row in found["connections"]:
        if row["name"] in wanted["connections"]:
            results.append({"kind": "connection", "name": row["name"], **_add(entry, row)})
    for row in found["skills"]:
        if row["name"] in wanted["skills"]:
            results.append({"kind": "skill", "name": row["name"], **_skill(folder / "skills" / row["name"])})
    return {"ok": all(item["state"] in ("added", "already") for item in results), "results": results}


def _add(entry: dict[str, Any], row: dict[str, Any]) -> dict[str, str]:
    slug, _label, server, needs, _detail = connectors._clean_entry(**row)
    for known in connectors.load():
        if known.id == slug:
            same = known.owner and dict(known.mcp or {}) == server and list(known.needs) == needs
            return {"state": "already", "reason": ""} if same else {"state": "refused", "reason": "a connection of that name is already there"}
    summary = f"From {entry['repository']} at {entry['commit'][:12]}. Not checked by Faraday."
    try:
        connectors.add(**row, summary=summary)
    except connectors.ConnectorError as exc:
        return {"state": "refused", "reason": directories.clean(str(exc), 200)}
    return {"state": "added", "reason": ""}


def _skill(source: Path) -> dict[str, str]:
    kept = paths.skills_dir() / source.name
    if kept.is_dir() and not kept.is_symlink() and market._hash_tree(kept) == market._hash_tree(source):
        return {"state": "already", "reason": ""}
    done = market.install(source)
    return {"state": "added", "reason": ""} if done.get("ok") else {"state": "refused", "reason": directories.clean(done.get("reason"), 200)}
