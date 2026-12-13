"""Filesystem, search, edit, todo and site scaffolding tools for the workbench."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import yaml

from . import documents
from .checkpoint import CheckpointError
from .tools_base import ToolContext, ToolError, ToolResult, _bounded, _fail

MAX_FILE_BYTES = 1_000_000
MAX_SEARCH_RESULTS = 100
SEARCH_SKIP = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}

# A missing library for a file that `fs_read` reads by itself.
_READER = re.compile(
    r"No module named '(?:pandas|openpyxl|xlrd|docx|PyPDF2|pypdf|pdfplumber|fitz)|"
    r"Missing optional dependency '(?:openpyxl|xlrd)|(?:pdftotext|xlsx2csv|docx2txt): (?:command )?not found"
)
_READER_HINT = (
    "That library is not here and is not needed: fs_read returns the text of a Word, Excel, PDF, notebook or "
    "SQLite file. Read the file with fs_read and work from what it returns."
)
_CONFLICT = re.compile(r"^<{7} .*?^={7}$.*?^>{7} ", re.M | re.S)

GLOB_LIMIT = 500
TODO_MARK = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}


def _tools_mod() -> Any:
    return sys.modules.get(f"{__package__}.tools")


def _preview_diff(path: Path, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path.name}",
            tofile=f"b/{path.name}",
        )
    )


def _read_text(path: Path) -> str:
    """The file's text with its own line endings (no CRLF -> LF translation)."""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def _write_atomic(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _fs_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path = ctx.resolve(args.get("path", "."), must_exist=True)
    if not path.is_dir():
        return _fail(f"not a directory: {path.relative_to(ctx.workspace)}")
    rows: list[dict[str, Any]] = []
    for entry in sorted(path.iterdir(), key=lambda item: item.name):
        # lstat: a symlink is reported as opaque; its target (possibly outside
        # the workspace) is neither followed for its kind nor for its size.
        try:
            info = entry.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode):
            kind, size = "symlink", None
        elif stat.S_ISDIR(info.st_mode):
            kind, size = "dir", None
        else:
            kind, size = "file", info.st_size if stat.S_ISREG(info.st_mode) else None
        rows.append({"name": entry.name, "kind": kind, "size": size})
    return ToolResult(
        True,
        output="\n".join(f"{row['kind']}\t{row['name']}" for row in rows),
        data={"entries": rows},
    )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _remember(ctx: ToolContext, path: Path, text: str, *, whole: bool = True) -> None:
    previous = ctx.reads.get(str(path), "")
    digest = _digest(text)
    # A file seen whole once stays "whole" while its text is unchanged.
    seen_whole = whole or previous == f"whole:{digest}"
    ctx.reads[str(path)] = f"{'whole' if seen_whole else 'part'}:{digest}"


def _require_read(ctx: ToolContext, path: Path, current: str, *, whole: bool = False) -> None:
    """An existing file is changed only after this run has read its current text.

    Replacing the whole file (`fs_write`) additionally needs a read that showed
    the whole file; a truncated or paged read only licenses targeted edits.
    """
    seen = ctx.reads.get(str(path))
    relative = path.relative_to(ctx.workspace)
    if seen is None:
        raise ToolError(f"read {relative} before changing it")
    kind, _, digest = seen.partition(":")
    if digest != _digest(current):
        raise ToolError(f"{relative} changed since this run read it; read it again")
    if whole and kind != "whole":
        raise ToolError(
            f"{relative} was only partly shown to this run; rewriting the whole file "
            "would lose what was not read - use fs_patch or fs_multi_edit"
        )


def _fs_read(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path = ctx.resolve(args.get("path"), must_exist=True)
    if not path.is_file():
        return _fail(f"not a regular file: {path.relative_to(ctx.workspace)}")
    size = path.stat().st_size
    document = documents.KINDS.get(path.suffix.lower(), "")
    if document == "notebook" and args.get("raw") is True:
        document = ""
    if document:
        try:
            text = documents.extract(path, ctx.workspace)
        except (documents.DocumentError, OSError) as exc:
            return _fail(f"cannot read {path.relative_to(ctx.workspace)}: {exc}")
    elif size > MAX_FILE_BYTES:
        return _fail(f"file is larger than the {MAX_FILE_BYTES}-byte read limit")
    else:
        try:
            text = _read_text(path)
        except (OSError, UnicodeDecodeError) as exc:
            return _fail(f"cannot read {path.relative_to(ctx.workspace)}: {exc}")
    lines = text.splitlines(keepends=True)
    offset = args.get("offset")
    limit = args.get("limit")
    paged = offset is not None or limit is not None
    if paged:
        try:
            first = max(1, int(offset or 1))
            count = max(1, int(limit or 2000))
        except (TypeError, ValueError):
            return _fail("offset and limit must be integers (1-based line numbers)")
        shown = "".join(lines[first - 1 : first - 1 + count])
    else:
        shown = text
    if document:
        shown = f"[{path.name} is a {document} file; its contents, read as text:]\n{shown}"
    bounded, truncated = _bounded(shown, ctx.max_output)
    data: dict[str, Any] = {
        "path": str(path.relative_to(ctx.workspace)),
        "bytes": size,
        "total_lines": len(lines),
    }
    if document:
        data["document"] = document  # its text is not the file, so nothing may be written back over it
    else:
        _remember(ctx, path, text, whole=not paged and not truncated)
        conflicts = len(_CONFLICT.findall(text))
        if conflicts:
            data["conflict_blocks"] = conflicts
            bounded += f"\n[{conflicts} unresolved merge conflict(s) in this file]\n"
    return ToolResult(True, output=bounded, truncated=truncated, data=data)


def _fs_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return _fail("query is required")
    root = ctx.resolve(args.get("path", "."), must_exist=True)
    needles = query.lower()

    def _search_file(file_path: Path) -> list[str]:
        """Search a single file and return matching lines in standard format."""
        try:
            mode = os.lstat(file_path).st_mode
        except OSError:
            return []
        if not stat.S_ISREG(mode):
            return []
        if file_path.is_symlink() or file_path.stat().st_size > MAX_FILE_BYTES:
            return []
        try:
            lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        matches: list[str] = []
        for number, line in enumerate(lines, 1):
            if needles in line.lower():
                matches.append(
                    f"{file_path.relative_to(ctx.workspace)}:{number}: {line[:400]}"
                )
                if len(matches) >= MAX_SEARCH_RESULTS:
                    return matches
        return matches

    if root.is_file():
        matches = _search_file(root)
        return ToolResult(
            True,
            output="\n".join(matches),
            data={"matches": len(matches), "truncated": len(matches) >= MAX_SEARCH_RESULTS},
        )
    if not root.is_dir():
        return _fail("search path must be a directory")

    matches: list[str] = []
    for directory, names, files in os.walk(root, followlinks=False):
        names[:] = [name for name in names if name not in SEARCH_SKIP]
        for name in files:
            path = Path(directory) / name
            try:
                mode = os.lstat(path).st_mode
            except OSError:
                continue
            if not stat.S_ISREG(mode):
                continue
            if path.is_symlink() or path.stat().st_size > MAX_FILE_BYTES:
                continue
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                if needles in line.lower():
                    matches.append(
                        f"{path.relative_to(ctx.workspace)}:{number}: {line[:400]}"
                    )
                    if len(matches) >= MAX_SEARCH_RESULTS:
                        return ToolResult(
                            True,
                            output="\n".join(matches),
                            data={"matches": len(matches), "truncated": True},
                        )
    return ToolResult(
        True,
        output="\n".join(matches),
        data={"matches": len(matches), "truncated": False},
    )


def _write_target(ctx: ToolContext, args: dict[str, Any], tool: str, *, must_exist: bool) -> Path:
    """Resolve a write target, refusing a missing path or a directory in words the model can act on.

    `resolve` defaults a missing path to the workspace root, which made a call that left `path`
    out die with a raw IsADirectoryError that a local model repeated unchanged.
    """
    if args.get("path") is None or not str(args.get("path")).strip():
        raise ToolError(
            f"{tool} needs a `path` argument: the file's path relative to the workspace, "
            "for example src/app.py. For a large file prefer fs_patch with a small old/new pair."
        )
    path = ctx.resolve(args.get("path"), must_exist=must_exist, write=True)
    if path.is_dir():
        relative = path.relative_to(ctx.workspace)
        raise ToolError(
            f"{relative or '.'} is a directory, not a file: give the path of a file inside it"
        )
    return path


def _write_preview(ctx: ToolContext, args: dict[str, Any]) -> tuple[Path, str, str]:
    path = _write_target(ctx, args, "fs_write", must_exist=False)
    content = str(args.get("content") or "")
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise ToolError(f"content is larger than the {MAX_FILE_BYTES}-byte write limit")
    before = _read_text(path) if path.exists() else ""
    if path.exists():
        _require_read(ctx, path, before, whole=True)
    return path, before, content


def _undefined_names(text: str) -> list[tuple[int, str]]:
    """(line, message) for names ruff says are undefined; nothing when ruff is not here.

    The text goes in on stdin and no project settings are read, so nothing in the folder runs.
    """
    facade = _tools_mod()
    sys_mod = getattr(facade, "sys", sys)
    shutil_mod = getattr(facade, "shutil", shutil)
    subproc_mod = getattr(facade, "subprocess", subprocess)
    beside = Path(sys_mod.executable).parent / "ruff"
    ruff = str(beside) if beside.is_file() else shutil_mod.which("ruff")
    if not ruff:
        return []
    try:
        done = subproc_mod.run(
            [ruff, "check", "--isolated", "--no-cache", "--select", "F821", "--output-format", "json", "-"],
            input=text, capture_output=True, text=True, timeout=5, cwd="/", check=False,
        )
        rows = json.loads(done.stdout)
        return [(int(row["location"]["row"]), str(row["message"])) for row in rows if row["code"] == "F821"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return []


def _diagnostics(ctx: ToolContext, path: Path, text: str, before: str = "") -> str:
    """Fast checks on the file just written; empty when it is clean.

    Python is compiled in-process and its undefined names listed when ruff is
    installed (only the ones this edit added); JavaScript goes through
    `node --check` when node is installed; JSON, TOML and YAML are parsed. The point is to tell the model about a broken edit in
    the same step, not to run the project's whole linter.
    """
    facade = _tools_mod()
    shutil_mod = getattr(facade, "shutil", shutil)
    relative = path.relative_to(ctx.workspace)
    problems: list[str] = []
    if path.suffix == ".py":
        try:
            compile(text, str(relative), "exec")
        except SyntaxError as exc:
            problems.append(f"{relative}:{exc.lineno}:{exc.offset}: {exc.msg}")
        except (ValueError, RecursionError, MemoryError) as exc:
            problems.append(f"{relative}: {exc or type(exc).__name__}")
        else:
            found = _undefined_names(text)
            old = {message for _line, message in _undefined_names(before)} if found and before else set()
            problems += [f"{relative}:{line}: {message}" for line, message in found if message not in old][:20]
    elif path.suffix in (".js", ".mjs", ".cjs") and shutil_mod.which("node"):
        from .tools_shell import _run_argv

        run_argv_fn = getattr(facade, "_run_argv", _run_argv)
        result = run_argv_fn(ctx, ["node", "--check", str(relative)])
        if not result.ok:
            problems.append(result.output.strip()[:2000] or result.error)
    elif path.suffix == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            problems.append(f"{relative}:{exc.lineno}:{exc.colno}: {exc.msg}")
        except RecursionError:
            problems.append(f"{relative}: nested too deeply to read")
    elif path.suffix == ".toml":
        try:
            tomllib.loads(text)
        except (tomllib.TOMLDecodeError, RecursionError) as exc:
            problems.append(f"{relative}: {exc or type(exc).__name__}")
    elif path.suffix in (".yml", ".yaml"):
        try:
            for _event in yaml.parse(text, Loader=yaml.SafeLoader):  # syntax only: no tags, no aliases expanded
                pass
        except (yaml.YAMLError, RecursionError) as exc:
            problems.append(f"{relative}: {' '.join(str(exc).split())[:300] or type(exc).__name__}")
    if not problems:
        return ""
    return "\ndiagnostics:\n" + "\n".join(problems)


def _written(
    ctx: ToolContext,
    path: Path,
    before: str,
    after: str,
    verb: str,
    *,
    created_dir_name: str | None = None,
) -> ToolResult:
    step: int | None = None
    checkpoint_note = ""
    if ctx.checkpoints is not None and ctx.run_id:
        try:
            rel_paths = [str(path.relative_to(ctx.workspace))]
            step = ctx.checkpoints.begin(ctx.run_id, ctx.workspace, rel_paths)
        except (CheckpointError, OSError) as exc:  # a full disk or a spent budget must not stop an approved write
            checkpoint_note = f"\nnote: not checkpointed ({exc}); this change cannot be rolled back"
    try:
        _write_atomic(path, after)
    except OSError as exc:
        return _fail(f"{verb} failed: {exc}")
    if step is not None:
        try:
            ctx.checkpoints.finish(ctx.run_id, step, ctx.workspace)
        except (CheckpointError, OSError) as exc:  # the write happened; do not report it as failed
            step = None
            checkpoint_note = f"\nnote: not checkpointed ({exc}); this change cannot be rolled back"
    _remember(ctx, path, after)
    relative = path.relative_to(ctx.workspace)
    summary = (
        f"wrote {len(after.encode('utf-8'))} bytes to {relative}"
        if verb == "write"
        else f"{verb}ed {relative}"
    )
    note = ""
    if created_dir_name:
        # The subdirectory named like the workspace was created on purpose by repeating
        # the call; say where the file is and what the root-relative path would have been.
        rooted = "/".join(relative.parts[1:]) or str(relative)
        note = (
            f"\nnote: the working directory is already the workspace root "
            f"{created_dir_name}, so the file is at {relative} (inside a subdirectory also "
            f"named {created_dir_name}); the root-relative path would be {rooted}"
        )
    data: dict[str, Any] = {"path": str(relative), "diff": _preview_diff(path, before, after)}
    if step is not None:
        data["checkpoint"] = step
    return ToolResult(
        True,
        output=summary + note + checkpoint_note + _diagnostics(ctx, path, after, before),
        data=data,
    )


def _fs_write(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, before, content = _write_preview(ctx, args)
    # Check whether the first component of the relative path equals the
    # workspace directory name and that directory did not exist before.
    ws_name = ctx.workspace.name
    parts = path.relative_to(ctx.workspace).parts
    created_dir_name: str | None = None
    if parts and parts[0] == ws_name:
        candidate = ctx.workspace / ws_name
        if not candidate.exists():
            # Per-run decline: first call is refused, second call writes.
            rel = str(path.relative_to(ctx.workspace))
            if rel not in ctx.declined:
                ctx.declined.add(rel)
                rooted = "/".join(parts[1:]) or rel
                return _fail(
                    f"declined: the working directory is already the workspace root "
                    f"{ws_name}, so paths are relative to it; use {rooted} instead. "
                    f"Repeating this identical call creates a subdirectory named {ws_name} "
                    f"on purpose."
                )
            created_dir_name = ws_name
    return _written(ctx, path, before, content, "write", created_dir_name=created_dir_name)


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _replace_once(before: str, old: str, new: str) -> str:
    """Replace one occurrence of `old`, forgiving whitespace the model got wrong.

    Exact first. Then line by line ignoring trailing spaces, then ignoring
    indentation as well. In that last case every non-blank line of the match
    must be off by the same amount; that shift is applied to `new`, and a block
    whose lines are off by different amounts is refused rather than guessed.
    The file's line endings are kept. More than one candidate is refused.
    """
    count = before.count(old)
    if count == 1:
        return before.replace(old, new, 1)
    if count > 1:
        raise ToolError(f"old text must occur exactly once; found {count}")
    crlf = "\r\n" in before
    lines = before.replace("\r\n", "\n").split("\n")
    want = old.replace("\r\n", "\n").strip("\n").split("\n")
    replacement = new.replace("\r\n", "\n").strip("\n").split("\n")
    for strict_indent in (True, False):
        def norm(line: str, strict: bool = strict_indent) -> str:
            return line.rstrip() if strict else line.strip()

        target = [norm(line) for line in want]
        hits = [
            start
            for start in range(len(lines) - len(want) + 1)
            if [norm(line) for line in lines[start : start + len(want)]] == target
        ]
        if len(hits) > 1:
            raise ToolError(f"old text matches {len(hits)} places; give more context")
        if not hits:
            continue
        start = hits[0]
        block = replacement
        if not strict_indent:
            matched = lines[start : start + len(want)]
            shifts = {
                len(_indent(have)) - len(_indent(given))
                for have, given in zip(matched, want, strict=True)
                if have.strip()
            }
            if len(shifts) != 1:
                raise ToolError(
                    "old text matches only if its lines are re-indented by different "
                    "amounts; send it with the file's exact indentation"
                )
            shift = shifts.pop()
            pad = (_indent(matched[0])[:1] or " ") * abs(shift)
            if shift >= 0:
                block = [(pad + line) if line.strip() else line for line in replacement]
            else:
                block = [
                    line[abs(shift):] if line[: abs(shift)].strip() == "" else line.lstrip()
                    for line in replacement
                ]
        result = "\n".join(lines[:start] + block + lines[start + len(want) :])
        return result.replace("\n", "\r\n") if crlf else result
    raise ToolError("old text was not found (also tried ignoring whitespace)")


def _patch_preview(ctx: ToolContext, args: dict[str, Any]) -> tuple[Path, str, str]:
    path = _write_target(ctx, args, "fs_patch", must_exist=True)
    old = str(args.get("old") or "")
    new = str(args.get("new") or "")
    if not old:
        raise ToolError("old text is required")
    before = _read_text(path)
    _require_read(ctx, path, before)
    return path, before, _replace_once(before, old, new)


def _fs_patch(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, before, after = _patch_preview(ctx, args)
    return _written(ctx, path, before, after, "patch")


def _multi_preview(ctx: ToolContext, args: dict[str, Any]) -> tuple[Path, str, str]:
    path = ctx.resolve(args.get("path"), must_exist=True, write=True)
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits:
        raise ToolError("edits must be a non-empty list of {old, new}")
    for number, edit in enumerate(edits, 1):
        if isinstance(edit, dict) and edit.get("path") and ctx.resolve(edit["path"]) != path:
            raise ToolError(
                f"fs_multi_edit changes one file per call, and edit {number} names {edit['path']}; "
                "nothing was changed - call it once for each file"
            )
    before = _read_text(path)
    _require_read(ctx, path, before)
    after = before
    for number, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or not str(edit.get("old") or ""):
            raise ToolError(f"edit {number} needs old text")
        try:
            after = _replace_once(after, str(edit["old"]), str(edit.get("new") or ""))
        except ToolError as exc:
            raise ToolError(f"edit {number}: {exc}; nothing was changed") from exc
    return path, before, after


def _fs_multi_edit(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, before, after = _multi_preview(ctx, args)
    return _written(ctx, path, before, after, "edit")


def _fs_glob(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
        return _fail("pattern must be a relative glob such as **/*.py")
    root = ctx.resolve(args.get("path", "."), must_exist=True)
    found: list[str] = []
    for match in sorted(root.glob(pattern)):
        relative = match.relative_to(ctx.workspace)
        if any(part in SEARCH_SKIP for part in relative.parts) or match.is_symlink():
            continue
        if not match.resolve().is_relative_to(ctx.workspace):
            continue
        found.append(str(relative))
        if len(found) >= GLOB_LIMIT:
            break
    return ToolResult(True, output="\n".join(found), data={"matches": len(found)})


def _todo_write(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    items = args.get("items")
    if not isinstance(items, list):
        return _fail("items must be a list of {content, status}")
    todos: list[dict[str, str]] = []
    for item in items[:50]:
        if not isinstance(item, dict) or not str(item.get("content") or "").strip():
            return _fail("every item needs content")
        status = str(item.get("status") or "pending")
        if status not in TODO_MARK:
            return _fail(f"status must be one of {', '.join(TODO_MARK)}")
        todos.append({"content": str(item["content"]).strip()[:200], "status": status})
    ctx.todos[:] = todos
    rendered = "\n".join(f"{TODO_MARK[t['status']]} {t['content']}" for t in todos)
    return ToolResult(True, output=rendered, data={"todos": todos})


def _site_target(ctx: ToolContext, args: dict[str, Any]) -> tuple[str, Path, int]:
    name = str(args.get("name") or "").strip()
    if not name:
        raise ToolError("name is required")
    target = ctx.resolve(args.get("path") or "", must_exist=False, write=True)
    if target.exists() and any(target.iterdir()):
        raise ToolError(f"{target.relative_to(ctx.workspace)} is not empty")
    try:
        port = int(args.get("port") or 0)
    except (TypeError, ValueError) as exc:
        raise ToolError("port must be an integer") from exc
    return name, target, port


def _site_preview_text(ctx: ToolContext, target: Path) -> str:
    from .. import sites as sites_mod

    files = sorted(
        str(path.relative_to(sites_mod.TEMPLATES / "basic"))
        for path in (sites_mod.TEMPLATES / "basic").rglob("*")
        if path.is_file()
    ) + ["package.json", "README.md"]
    base = target.relative_to(ctx.workspace)
    return "\n".join(f"+ {base}/{name}" for name in files)


def _site_create(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from .. import sites as sites_mod

    name, target, port = _site_target(ctx, args)
    try:
        sites_mod.check_available(name, port)
        site = sites_mod.scaffold(name, target, port=port)
        sites_mod.register(site)
    except sites_mod.SiteError as exc:
        return _fail(str(exc))
    return ToolResult(
        True,
        output=(
            f"created {site['name']} in {target.relative_to(ctx.workspace)}; "
            f"nothing is running yet, so do not say it is hosted or live. To start it: "
            f"PORT={site['port']} node server/server.mjs, then the page is {site['url']} and the dashboard "
            f"{site['dashboard_url']}; host with deploy/{site['unit']}; registered for faraday check"
        ),
        data=site,
    )
