from __future__ import annotations

import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import config, plugin_api
from ..exports import resolve_exports_dir
from .tools_base import ToolContext, ToolError, ToolPreview, ToolResult


MAX_COPY_BYTES = 100 * 1024 * 1024


def review_folder(cfg: dict) -> Path:
    return Path(cfg.get("workbench", {}).get("review_folder", "~/Faraday Review")).expanduser()


def roots(cfg: dict) -> list[Path]:
    data_dir = config.data_dir(cfg)
    exports_dir = resolve_exports_dir()
    return [
        data_dir / "designs",
        data_dir / "models",
        exports_dir / "models",
        exports_dir / "listings",
        review_folder(cfg),
    ]


# Patterns that look like secrets or hidden files
_SECRET_RE = re.compile(r"^\.|^(?:\.env|id_rsa)$|token|\.pem$|\.key$", re.IGNORECASE)

# General words that should be ignored when filtering
_IGNORE_WORDS = {"models", "prints", "all", "the", "my", "your", "made", "make", "list", "show", "get", "give", "find", "search", "everything", "every", "thing", "things", "some", "any", "these", "those", "this", "that", "you", "he", "she", "it", "we", "they", "him", "her", "us", "them", "his", "its", "our", "their"}


def _is_secret(name: str) -> bool:
    """Return True if the filename looks like a secret or hidden file."""
    return bool(_SECRET_RE.search(name))


def _collect_files(folder: Path) -> list[Path]:
    """Collect regular files in *folder*, skipping symlinks and secrets.

    Uses lstat so symlinks are detected without following them.
    """
    result: list[Path] = []
    if not folder.is_dir():
        return result
    for entry in folder.iterdir():
        try:
            entry.lstat()
        except OSError:
            continue
        # Skip symlinks entirely (don't follow)
        if os.path.islink(str(entry)):
            continue
        if not os.path.isfile(str(entry)):
            continue
        if _is_secret(entry.name):
            continue
        result.append(entry)
    return result


SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", ".worktrees"})
MAX_DEPTH = 5


def _registered_made_kinds() -> set[str]:
    """Return the set of registered made-thing suffixes (lower-case, with dot)."""
    return set(plugin_api.active().made_kinds.keys())


def project_models(workspace: Path) -> list[dict[str, Any]]:
    """Folders inside the project that hold a registered made kind: one thing each, named by their path in the project."""
    root = Path(workspace)
    found: list[dict[str, Any]] = []
    kinds = _registered_made_kinds()

    def walk(folder: Path, depth: int) -> None:
        files = _collect_files(folder)
        if folder != root and any(f.suffix.lower() in kinds for f in files):
            mtime = max(f.stat().st_mtime for f in files)
            found.append({
                "name": folder.relative_to(root).as_posix(),
                "when": datetime.fromtimestamp(mtime).isoformat(),
                "source": "project",
                "files": [{"path": str(f)} for f in files],
            })
        if depth >= MAX_DEPTH:
            return
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for entry in entries:
            if entry.name in SKIP_DIRS or entry.name.startswith(".") or os.path.islink(str(entry)) or not entry.is_dir():
                continue
            walk(entry, depth + 1)

    walk(root, 0)
    return found


def things(cfg: dict, words: str | None = None, limit: int = 20, workspace: Path | None = None) -> tuple[list[dict[str, Any]], int]:
    """Return (items, total) where *total* is the count before limiting."""
    all_things: list[dict[str, Any]] = []
    data_dir = config.data_dir(cfg)
    exports_dir = resolve_exports_dir()
    review_dir = review_folder(cfg)

    # 1. designs: files grouped by name without extension
    designs_dir = data_dir / "designs"
    if designs_dir.is_dir():
        groups: dict[str, list[Path]] = {}
        for f in designs_dir.iterdir():
            try:
                f.lstat()
            except OSError:
                continue
            if os.path.islink(str(f)):
                continue
            if not f.is_file():
                continue
            if _is_secret(f.name):
                continue
            if f.name == "index.json":
                continue  # the catalogue record, not a thing
            name = f.stem
            groups.setdefault(name, []).append(f)
        for name, files in sorted(groups.items()):
            mtime = max(f.stat().st_mtime for f in files)
            all_things.append({
                "name": name,
                "when": datetime.fromtimestamp(mtime).isoformat(),
                "source": "designs",
                "files": [{"path": str(f.absolute())} for f in files]
            })

    # 2. models: one thing per folder in data_dir/models/<name>/
    models_dir = data_dir / "models"
    if models_dir.is_dir():
        for folder in sorted(models_dir.iterdir(), key=lambda p: p.name):
            try:
                folder.lstat()
            except OSError:
                continue
            if os.path.islink(str(folder)):
                continue
            if not folder.is_dir():
                continue
            if _is_secret(folder.name):
                continue
            files = _collect_files(folder)
            if files:
                mtime = max(f.stat().st_mtime for f in files)
                all_things.append({
                    "name": folder.name,
                    "when": datetime.fromtimestamp(mtime).isoformat(),
                    "source": "models",
                    "files": [{"path": str(f)} for f in files]
                })

    # 3. exports/models: registered made kinds with previews/<name>.png
    exports_models = exports_dir / "models"
    if exports_models.is_dir():
        kinds = _registered_made_kinds()
        for suffix in sorted(kinds):
            for model_file in sorted(exports_models.glob(f"*{suffix}"), key=lambda p: p.name):
                if os.path.islink(str(model_file)):
                    continue
                if _is_secret(model_file.name):
                    continue
                name = model_file.stem
                preview = exports_models / "previews" / f"{name}.png"
                files_list = [model_file.absolute()]
                if preview.exists() and not os.path.islink(str(preview)):
                    files_list.append(preview.absolute())
                mtime = model_file.stat().st_mtime
                all_things.append({
                    "name": name,
                    "when": datetime.fromtimestamp(mtime).isoformat(),
                    "source": "exports",
                    "files": [{"path": str(f)} for f in files_list]
                })

    # 4. exports/listings: one thing per file
    listings_dir = exports_dir / "listings"
    if listings_dir.is_dir():
        for f in sorted(listings_dir.iterdir(), key=lambda p: p.name):
            try:
                f.lstat()
            except OSError:
                continue
            if os.path.islink(str(f)):
                continue
            if not f.is_file():
                continue
            if _is_secret(f.name):
                continue
            mtime = f.stat().st_mtime
            all_things.append({
                "name": f.stem,
                "when": datetime.fromtimestamp(mtime).isoformat(),
                "source": "exports",
                "files": [{"path": str(f.absolute())}]
            })

    # 5. review folder: one thing per folder
    if review_dir.is_dir():
        for folder in sorted(review_dir.iterdir(), key=lambda p: p.name):
            try:
                folder.lstat()
            except OSError:
                continue
            if os.path.islink(str(folder)):
                continue
            if not folder.is_dir():
                continue
            if _is_secret(folder.name):
                continue
            files = _collect_files(folder)
            if files:
                mtime = max(f.stat().st_mtime for f in files)
                all_things.append({
                    "name": folder.name,
                    "when": datetime.fromtimestamp(mtime).isoformat(),
                    "source": "review",
                    "files": [{"path": str(f)} for f in files]
                })

    if workspace is not None:
        all_things.extend(project_models(Path(workspace)))

    # Sort newest first (by when string which is ISO format)
    all_things.sort(key=lambda x: x["when"], reverse=True)

    total = len(all_things)

    # Filter by words
    if words and words.strip():
        search_terms = [w.lower() for w in words.split() if w.lower() not in _IGNORE_WORDS]
        if search_terms:
            filtered = []
            for t in all_things:
                if any(term in t["name"].lower() for term in search_terms):
                    filtered.append(t)
            all_things = filtered

    # Apply limit (after word filter)
    capped = min(limit, 50)
    items = all_things[:capped]

    return items, total


def review_note(cfg: dict) -> str:
    """Where copies go, said in the listing itself so the model does not go looking for it."""
    return (
        f"Review folder (`put_for_review` copies here): {review_folder(cfg)}. "
        "These things are Faraday's own, kept apart from the project on purpose; name them to `put_for_review`, never by path."
    )


def made_things(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    words = args.get("words")
    words = words if isinstance(words, str) else None
    try:
        limit = max(1, int(args.get("limit", 20)))
    except (TypeError, ValueError):
        raise ToolError("limit must be a whole number") from None

    items, total = things(ctx.cfg, words=words, limit=limit, workspace=ctx.workspace)

    output_parts: list[str] = []

    if not items:
        if words and words.strip():
            # Word filter matched nothing — say so and list what exists
            _, total_all = things(ctx.cfg, words=None, limit=50, workspace=ctx.workspace)
            if total_all > 0:
                full_items, _ = things(ctx.cfg, words=None, limit=5, workspace=ctx.workspace)
                examples = ", ".join(i["name"] for i in full_items)
                output_parts.append(f"Nothing found matching '{words}'.")
                output_parts.append(f"Available things include: {examples}")
            else:
                output_parts.append("Nothing found — nothing has been made yet.")
        else:
            # No words, nothing at all — list the places looked in
            data_dir = config.data_dir(ctx.cfg)
            exports_dir = resolve_exports_dir()
            review_dir = review_folder(ctx.cfg)
            output_parts.append("Nothing found — nothing has been made yet.")
            output_parts.append(f"Looked in: designs ({data_dir / 'designs'}), models ({data_dir / 'models'}), "
                                f"exports/models ({exports_dir / 'models'}), exports/listings ({exports_dir / 'listings'}), "
                                f"review ({review_dir})")
    else:
        # Say how many were left out
        if total > len(items):
            output_parts.append(f"{total - len(items)} more")

        for item in items:
            output_parts.append(f"{item['name']} ({item['when']}) from {item['source']}")
            for f in item["files"]:
                output_parts.append(f"  - {f['path']}")

    output_parts.append(review_note(ctx.cfg))
    return ToolResult(True, output="\n".join(output_parts), data={"items": items, "total": total})


def _all_things(cfg: dict, workspace: Path | None = None) -> list[dict[str, Any]]:
    """Return every made thing without capping."""
    items, _ = things(cfg, words=None, limit=10_000, workspace=workspace)
    return items


def _check_review_folder(cfg: dict) -> Path:
    dest = review_folder(cfg)
    parent = dest.parent
    if not parent.is_dir():
        raise ToolError(f"review folder parent does not exist: {parent}")
    data_dir = config.data_dir(cfg).resolve()
    exports_dir = resolve_exports_dir().resolve()
    resolved_dest = dest.resolve() if dest.exists() else (parent.resolve() / dest.name)
    for forbidden in (data_dir / "designs", data_dir / "models", exports_dir / "models", exports_dir / "listings"):
        if resolved_dest == forbidden or resolved_dest.is_relative_to(forbidden):
            raise ToolError(f"review folder cannot sit inside what Faraday made: {dest}")
    return dest


def _plan_put_for_review(ctx: ToolContext, args: dict[str, Any]) -> tuple[Path, list[dict[str, Any]], list[str]]:
    if not ctx.attended:
        raise ToolError("put_for_review is refused in an unattended run")
    if ctx.subagent:
        raise ToolError("put_for_review is refused in a subagent run")

    raw_things = args.get("things")
    if not isinstance(raw_things, list) or not raw_things:
        raise ToolError("things must be a non-empty list of names from made_things")
    names = [str(n or "").strip() for n in raw_things]
    if any(not n for n in names):
        raise ToolError("each thing name must be non-empty")

    dest_root = _check_review_folder(ctx.cfg)
    everything = _all_things(ctx.cfg, ctx.workspace)
    selected = []
    for wanted in names:
        # If the wanted text is an absolute path inside the workspace, convert it to a relative name.
        try:
            abs_wanted = Path(wanted).resolve()
            if Path(wanted).is_absolute() and abs_wanted.is_relative_to(ctx.workspace.resolve()):
                wanted = str(abs_wanted.relative_to(ctx.workspace.resolve()))
        except (ValueError, TypeError):
            pass
        # "exports/roach" names one of two things both called "roach"; a bare name must be the only one.
        source, _, bare = wanted.rpartition("/") if "/" in wanted else ("", "", wanted)
        found = [item for item in everything if item["name"] == bare and (not source or item["source"] == source)]
        # If no match by bare name, try matching the full wanted text as a project path.
        if not found:
            found = [item for item in everything if item["name"] == wanted]
        if not found:
            raise ToolError(f"{wanted} is not one of the things Faraday made")
        # What is already in the review folder is the copy, not another thing of that name.
        found = [item for item in found if item["source"] != "review"] or found
        if len(found) > 1:
            where = ", ".join(f"{item['source']}/{bare}" for item in found)
            raise ToolError(f"more than one thing is called {bare}: name one of {where}")
        selected.append(found[0])
    total_bytes = 0
    for item in selected:
        for f in item["files"]:
            try:
                total_bytes += Path(f["path"]).stat().st_size
            except OSError:
                pass
    if total_bytes > MAX_COPY_BYTES:
        raise ToolError(f"copy is too big ({total_bytes} bytes > {MAX_COPY_BYTES} limit)")
    return dest_root, selected, names


def preview_put_for_review(ctx: ToolContext, args: dict[str, Any]) -> ToolPreview:
    dest_root, selected, _ = _plan_put_for_review(ctx, args)
    target = str(dest_root / selected[0]["name"]) if len(selected) == 1 else str(dest_root)
    lines: list[str] = []
    for item in selected:
        dest_dir = dest_root / item["name"]
        for f in item["files"]:
            src = Path(f["path"])
            lines.append(f"{src.name} -> {dest_dir / src.name}")
    return ToolPreview(
        "write",
        target,
        "\n".join(lines),
        reason="Copy made things to the review folder (copies files, does not move originals).",
    )


def put_for_review(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    dest_root, selected, _ = _plan_put_for_review(ctx, args)
    dest_root.mkdir(exist_ok=True)
    copied: list[str] = []
    skipped: list[str] = []
    for item in selected:
        name = item["name"]
        dest_dir = dest_root / name
        if item["source"] == "review" or dest_dir.exists():
            skipped.append(f"{name} is already in {dest_dir}")
            continue
        try:
            dest_dir.mkdir(parents=True)
            for f in item["files"]:
                src = Path(f["path"])
                if src.is_file() and not src.is_symlink():
                    shutil.copy2(src, dest_dir / src.name)
            copied.append(f"{name} -> {dest_dir}")
        except OSError as exc:
            shutil.rmtree(dest_dir, ignore_errors=True)
            return ToolResult(False, output="\n".join(f"  - {c}" for c in copied) if copied else "", error=f"copy of {name} failed: {exc}")
    parts: list[str] = []
    if copied:
        parts.append("Copied (not moved):\n" + "\n".join(f"  - {c}" for c in copied))
    if skipped:
        parts.append("Skipped:\n" + "\n".join(f"  - {s}" for s in skipped))
    parts.append(
        f"To look at them: open {dest_root} in the file manager; each thing has its own folder. "
        "A .png is a preview picture and opens in any image viewer; model files open in the program for their kind."
    )
    return ToolResult(True, output="\n".join(parts), data={"copied": copied, "skipped": skipped})
