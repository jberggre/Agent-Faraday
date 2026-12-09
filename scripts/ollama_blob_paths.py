#!/usr/bin/env python3
"""Resolve installed Ollama tags to their underlying GGUF/mmproj blob paths.

Read-only helper: queries `ollama list` and `ollama show <tag> --modelfile`,
checks whether the current user can read the resolved blob paths, and reports
either the verified GGUF paths (distinguishing weights, mmproj, and draft
blobs where readable) or the exact permission command needed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_TAGS = [
    "qwen4:35b-a3b",
    "gemma4:26b-a4b",
    "gemma4:12b",
    "deepseek-r1:14b",
    "gpt-oss:20b",
    "nomic-embed-text:latest",
]

DIRECTIVE_RE = re.compile(r"^(FROM|DRAFT|ADAPTER)\s+(\S+)\s*$")


def installed_tags() -> list[str]:
    done = subprocess.run(["ollama", "list"], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return []
    tags: list[str] = []
    for line in done.stdout.splitlines()[1:]:
        parts = line.split()
        if parts:
            tags.append(parts[0])
    return tags


def show_modelfile(tag: str) -> str:
    done = subprocess.run(
        ["ollama", "show", tag, "--modelfile"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"ollama show failed for {tag}")
    return done.stdout


def inspect_gguf_header(path: Path) -> dict[str, Any]:
    """Read GGUF magic/version and basic metadata without parsing full tensors."""
    info: dict[str, Any] = {
        "path": str(path),
        "readable": False,
        "size_bytes": None,
        "gguf": False,
    }
    try:
        st = path.stat()
        info["size_bytes"] = st.st_size
        with path.open("rb") as fh:
            magic = fh.read(4)
            info["readable"] = True
            info["gguf"] = magic == b"GGUF"
            if magic == b"GGUF":
                version, tensor_count, kv_count = struct.unpack("<IQQ", fh.read(20))
                info["gguf_version"] = version
                info["tensor_count"] = tensor_count
                info["kv_count"] = kv_count
                # Peek at first few KV keys (up to 64) to detect clip/mmproj vs LLM
                arch = None
                for _ in range(min(kv_count, 32)):
                    raw_len = fh.read(8)
                    if len(raw_len) < 8:
                        break
                    (klen,) = struct.unpack("<Q", raw_len)
                    if klen > 4096:
                        break
                    key = fh.read(klen).decode("utf-8", "replace")
                    raw_vtype = fh.read(4)
                    if len(raw_vtype) < 4:
                        break
                    (vtype,) = struct.unpack("<I", raw_vtype)
                    val = _skip_or_read_gguf_value(fh, vtype, read_str=(key == "general.architecture"))
                    if key == "general.architecture" and isinstance(val, str):
                        arch = val
                        break
                    if val is _STOP:
                        break
                if arch:
                    info["architecture"] = arch
    except OSError as exc:
        info["error"] = str(exc)
    return info


_STOP = object()


def _skip_or_read_gguf_value(fh: Any, vtype: int, *, read_str: bool = False) -> Any:
    fixed = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    if vtype in fixed:
        fh.read(fixed[vtype])
        return None
    if vtype == 8:  # string
        raw_len = fh.read(8)
        if len(raw_len) < 8:
            return _STOP
        (slen,) = struct.unpack("<Q", raw_len)
        if slen > 1_000_000:
            return _STOP
        data = fh.read(slen)
        return data.decode("utf-8", "replace") if read_str else None
    return _STOP


def resolve_tag(tag: str) -> dict[str, Any]:
    text = show_modelfile(tag)
    blobs: list[dict[str, Any]] = []
    for line in text.splitlines():
        match = DIRECTIVE_RE.match(line.strip())
        if not match:
            continue
        kind, target = match.groups()
        if not target.startswith("/"):
            continue
        meta = inspect_gguf_header(Path(target))
        meta["directive"] = kind
        blobs.append(meta)
    all_readable = bool(blobs) and all(bool(b.get("readable")) for b in blobs)
    return {
        "tag": tag,
        "blobs": blobs,
        "all_readable": all_readable,
    }


def _safe_tag_stem(tag: str) -> str:
    base = tag.split("/")[-1]
    if base.endswith(":latest"):
        base = base[: -len(":latest")]
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", base).strip("-")


def _replace_link(link_path: Path, target: Path) -> bool:
    """Point link_path at target. A real file already there is left alone (it is not ours)."""
    if link_path.exists() and not link_path.is_symlink():
        print(f"skipped {link_path}: a regular file is there, not a link; move it to let the link be made",
              file=sys.stderr)
        return False
    if link_path.is_symlink():
        link_path.unlink()
    link_path.symlink_to(target)
    return True


def sync_links(models: list[dict[str, Any]], link_dir: Path) -> list[dict[str, str]]:
    """Create stable GGUF/mmproj/draft symlinks pointing at resolved Ollama blobs."""
    link_dir.mkdir(parents=True, exist_ok=True)
    created: list[dict[str, str]] = []
    for entry in models:
        tag = str(entry.get("tag") or "")
        stem = _safe_tag_stem(tag)
        if not stem:
            continue
        blobs = entry.get("blobs") or []
        from_blobs = [b for b in blobs if b.get("directive") == "FROM" and b.get("readable")]
        draft_blobs = [b for b in blobs if b.get("directive") == "DRAFT" and b.get("readable")]
        for blob in from_blobs:
            arch = str(blob.get("architecture") or "")
            suffix = "-mmproj.gguf" if arch == "clip" else ".gguf"
            link_path = link_dir / f"{stem}{suffix}"
            target = Path(str(blob["path"]))
            if not _replace_link(link_path, target):
                continue
            created.append({"tag": tag, "link": str(link_path), "target": str(target), "role": "mmproj" if arch == "clip" else "model"})
        for blob in draft_blobs:
            link_path = link_dir / f"{stem}-draft.gguf"
            target = Path(str(blob["path"]))
            if not _replace_link(link_path, target):
                continue
            created.append({"tag": tag, "link": str(link_path), "target": str(target), "role": "draft"})
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve Ollama model tags to GGUF blob paths.")
    parser.add_argument("tags", nargs="*", help="Ollama tags to inspect (default: installed tags).")
    parser.add_argument(
        "--sync-links",
        nargs="?",
        const=str(Path.home() / ".local" / "share" / "faraday" / "models"),
        default=None,
        metavar="DIR",
        help="Create stable *.gguf symlinks in DIR (default: ~/.local/share/faraday/models).",
    )
    args = parser.parse_args(argv)

    tags = args.tags or installed_tags() or DEFAULT_TAGS
    results: list[dict[str, Any]] = []
    any_unreadable = False
    for tag in tags:
        try:
            entry = resolve_tag(tag)
        except RuntimeError as exc:
            entry = {"tag": tag, "error": str(exc), "blobs": [], "all_readable": False}
        results.append(entry)
        if entry["blobs"] and not entry["all_readable"]:
            any_unreadable = True

    output: dict[str, Any] = {
        "user": os.environ.get("USER", ""),
        "store_readable": not any_unreadable,
        "models": results,
    }
    if args.sync_links is not None:
        output["links"] = sync_links(results, Path(args.sync_links).expanduser())
    if any_unreadable:
        user = os.environ.get("USER") or "$USER"
        output["remediation"] = (
            f"Ollama blobs are unreadable by '{user}'. Grant read access via "
            f"`sudo usermod -aG ollama {user}` (then start a new login shell / `sg ollama`) "
            "or run llama-server under systemd with `SupplementaryGroups=ollama`."
        )
    print(json.dumps(output, indent=2))
    return 0 if not any_unreadable else 2


if __name__ == "__main__":
    raise SystemExit(main())
