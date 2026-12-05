"""Editable outputs (briefs, drafts, documents, dashboards) with revision history and safe previews."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
from datetime import UTC, datetime
from html import escape as html_escape
from pathlib import Path
from typing import Any

from .. import config as config_mod


OUTPUT_KINDS = ("brief", "draft", "document", "dashboard")


def _data_dir(cfg: dict[str, Any]) -> Path:
    paths_cfg = (cfg.get("paths") or {})
    raw = paths_cfg.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw)
    return config_mod.data_dir(cfg)


def _safe_id(output_id: str) -> str:
    clean = str(output_id or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or not all(c.isalnum() or c in "-_" for c in clean):
        raise ValueError(f"invalid output_id {output_id!r}")
    return clean


def _output_file(cfg: dict[str, Any], output_id: str) -> Path:
    d = _data_dir(cfg) / "made_outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_safe_id(output_id)}.json"


def _revisions_file(cfg: dict[str, Any], output_id: str) -> Path:
    d = _data_dir(cfg) / "made_outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_safe_id(output_id)}.revisions.json"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    closed = False
    try:
        os.write(fd, data)
        os.fsync(fd)
        os.close(fd)
        closed = True
        os.replace(tmp_path, str(path))
    except BaseException:
        if not closed:
            with __import__("contextlib").suppress(OSError):
                os.close(fd)
        with __import__("contextlib").suppress(OSError):
            os.unlink(tmp_path)
        raise


def create_output(
    cfg: dict[str, Any],
    kind: str,
    title: str,
    content: str,
    *,
    source_job_id: str = "",
) -> dict[str, Any]:
    if kind not in OUTPUT_KINDS:
        raise ValueError(f"invalid kind {kind!r}; must be one of {sorted(OUTPUT_KINDS)}")

    output_id = f"out-{secrets.token_hex(6)}"
    now = datetime.now(UTC).isoformat()
    out: dict[str, Any] = {
        "id": output_id,
        "kind": kind,
        "title": title,
        "content": content,
        "version": 1,
        "source_job_id": source_job_id,
        "created_at": now,
        "updated_at": now,
    }
    _atomic_write(_output_file(cfg, output_id), json.dumps(out, indent=2).encode("utf-8"))
    return out


def update_output(
    cfg: dict[str, Any],
    output_id: str,
    *,
    content: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    path = _output_file(cfg, output_id)
    if not path.exists():
        raise KeyError(f"output {output_id!r} not found")

    out = json.loads(path.read_text(encoding="utf-8"))

    # Snapshot previous state as revision into .revisions.json
    revs_path = _revisions_file(cfg, output_id)
    old_revs: list[dict[str, Any]] = []
    if revs_path.exists():
        try:
            old_revs = json.loads(revs_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            old_revs = []

    old_revs.append({
        "version": out["version"],
        "title": out["title"],
        "content": out["content"],
        "saved_at": out["updated_at"],
    })
    _atomic_write(revs_path, json.dumps(old_revs, indent=2).encode("utf-8"))

    if title is not None:
        out["title"] = title
    if content is not None:
        out["content"] = content
    out["version"] += 1
    out["updated_at"] = datetime.now(UTC).isoformat()

    _atomic_write(path, json.dumps(out, indent=2).encode("utf-8"))
    return out


def get_output(cfg: dict[str, Any], output_id: str) -> dict[str, Any] | None:
    path = _output_file(cfg, output_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def list_outputs(cfg: dict[str, Any], kind: str = "") -> list[dict[str, Any]]:
    d = _data_dir(cfg) / "made_outputs"
    if not d.exists():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(d.glob("*.json")):
        if p.name.endswith(".revisions.json"):
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if kind and obj.get("kind") != kind:
                continue
            items.append(obj)
        except (json.JSONDecodeError, OSError):
            continue
    return items


def list_revisions(cfg: dict[str, Any], output_id: str) -> list[dict[str, Any]]:
    revs_path = _revisions_file(cfg, output_id)
    if not revs_path.exists():
        raise KeyError(f"output {output_id!r} not found")
    try:
        data = json.loads(revs_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        return []
    except (json.JSONDecodeError, OSError):
        raise KeyError(f"output {output_id!r} not found")


def _convert_markdown(text: str) -> str:
    """Convert basic markdown lines to safe escaped HTML."""
    lines = text.split("\n")
    result: list[str] = []
    in_ul = False

    for line in lines:
        if line.startswith("## "):
            if in_ul:
                result.append("</ul>")
                in_ul = False
            safe = html_escape(line[3:])
            result.append(f"<h2>{safe}</h2>")
        elif line.startswith("# "):
            if in_ul:
                result.append("</ul>")
                in_ul = False
            safe = html_escape(line[2:])
            result.append(f"<h1>{safe}</h1>")
        elif line.startswith("- "):
            if not in_ul:
                result.append("<ul>")
                in_ul = True
            safe = html_escape(line[2:])
            result.append(f"<li>{safe}</li>")
        elif line.strip() == "":
            if in_ul:
                result.append("</ul>")
                in_ul = False
            result.append("")
        else:
            if in_ul:
                result.append("</ul>")
                in_ul = False
            safe = html_escape(line)
            result.append(f"<p>{safe}</p>")

    if in_ul:
        result.append("</ul>")

    return "\n".join(result)


def render_output_preview(output: dict[str, Any]) -> dict[str, Any]:
    kind = output.get("kind", "")
    title = html_escape(output.get("title", ""))

    if kind == "dashboard":
        # For dashboards, try to parse JSON and render safe metric cards
        raw = output.get("content", "")
        safe_title = title
        try:
            data = json.loads(raw)
            cards_html = ""
            if isinstance(data, dict) and "metrics" in data:
                for m in data["metrics"]:
                    label = html_escape(str(m.get("label", "")))
                    value = html_escape(str(m.get("value", "")))
                    cards_html += f'<div class="metric-card"><strong>{label}</strong>: {value}</div>'
            elif isinstance(data, list):
                for item in data:
                    label = html_escape(str(item.get("label", str(item))))
                    value = html_escape(str(item.get("value", "")))
                    cards_html += f'<div class="metric-card"><strong>{label}</strong>: {value}</div>'
            else:
                cards_html = f"<p>{html_escape(raw)}</p>"
        except (json.JSONDecodeError, TypeError):
            cards_html = f"<p>{html_escape(raw)}</p>"
        return {"kind": kind, "title": safe_title, "html": cards_html}

    html_content = _convert_markdown(output.get("content", ""))
    return {"kind": kind, "title": title, "html": html_content}
