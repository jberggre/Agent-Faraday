"""Atomic receipt and local-answer storage for box reviews.

Every review run writes a 0600 JSON receipt under
``<home>/box/receipts/<yyyy-mm>/<id>.json`` and, when the model produced a
local answer worth keeping, a matching 0600 file under
``<home>/box/local_answers/<id>.json``.  Writes are atomic: a temp file is
created with 0600, filled, fsynced, and moved into place with ``os.replace``.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from faraday_ops import paths

# Fields recorded on every receipt, in a stable order.
_RECEIPT_FIELDS = (
    "id",
    "ts",
    "tool",
    "tool_version",
    "event",
    "workspace",
    "kind",
    "question_redacted",
    "items",
    "seat",
    "provider",
    "model",
    "sandbox",
    "took_s",
    "return",
    "scrub",
    "sent_back_sha256",
    "sent_back_chars",
)


def receipts_dir(home: Path | None = None) -> Path:
    """Directory holding monthly receipt folders."""
    return paths.home(home) / "box" / "receipts"


def local_answers_dir(home: Path | None = None) -> Path:
    """Directory holding one local-answer file per receipt id."""
    return paths.home(home) / "box" / "local_answers"


def new_receipt_id(now: datetime | None = None) -> str:
    """Return ``fb-YYYYMMDD-<6hex>``, the receipt identifier format."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d")
    return f"fb-{stamp}-{os.urandom(3).hex()}"


def _private_dir(path: Path) -> None:
    """Create *path* (and parents) with 0700 permissions."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def _write_atomic(path: Path, data: bytes) -> None:
    """Write *data* to *path* atomically with 0600 permissions."""
    _private_dir(path.parent)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}.{time.time_ns()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _redact_question(question: str) -> str:
    """Collapse whitespace and cap the stored question at 200 characters."""
    flat = " ".join(str(question or "").split())
    return flat[:200]


def write_receipt(
    record: dict[str, Any],
    *,
    home: Path | None = None,
    local_answer: dict[str, Any] | str | None = None,
) -> Path:
    """Write one receipt atomically and return its path.

    *record* must carry at least ``id``.  Missing bookkeeping fields are filled
    in; ``raw_return`` is stored only when the caller provides it.  When
    *local_answer* is supplied, it is written atomically (0600) next to the
    receipt under ``local_answers_dir``.
    """
    if not isinstance(record, dict) or not record.get("id"):
        raise ValueError("receipt record must be a dict with an 'id'")
    receipt_id = str(record["id"])
    month = str(record.get("ts") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))[:7]
    path = receipts_dir(home) / month / f"{receipt_id}.json"

    stored: dict[str, Any] = {}
    for field in _RECEIPT_FIELDS:
        if field in record:
            stored[field] = record[field]
    stored.setdefault("ts", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    stored["question_redacted"] = _redact_question(str(record.get("question_redacted") or ""))
    if "raw_return" in record:
        stored["raw_return"] = record["raw_return"]

    _write_atomic(path, (json.dumps(stored, indent=2, sort_keys=True) + "\n").encode("utf-8"))

    if local_answer is not None:
        answer_path = local_answers_dir(home) / f"{receipt_id}.json"
        if isinstance(local_answer, str):
            payload: dict[str, Any] = {"id": receipt_id, "text": local_answer}
        else:
            payload = dict(local_answer)
            payload.setdefault("id", receipt_id)
        _write_atomic(answer_path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return path


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"receipt file is not a JSON object: {path}")
    return data


def read_receipt(receipt_id: str, home: Path | None = None) -> dict[str, Any]:
    """Return the receipt dict for *receipt_id*; FileNotFoundError when absent."""
    root = receipts_dir(home)
    matches = sorted(root.glob(f"*/{receipt_id}.json"))
    if not matches:
        raise FileNotFoundError(f"no receipt named {receipt_id!r}")
    return _read_json(matches[0])


def read_local_answer(receipt_id: str, home: Path | None = None) -> dict[str, Any]:
    """Return the stored local answer for *receipt_id*; FileNotFoundError when absent."""
    path = local_answers_dir(home) / f"{receipt_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"no local answer for {receipt_id!r}")
    return _read_json(path)


def list_receipts(home: Path | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Return receipts newest-first, capped at *limit* entries."""
    root = receipts_dir(home)
    if not root.is_dir():
        return []
    files = sorted(root.glob("*/*.json"), key=lambda p: p.name, reverse=True)
    out: list[dict[str, Any]] = []
    for path in files[: max(0, int(limit))]:
        try:
            out.append(_read_json(path))
        except (OSError, ValueError):
            continue
    return out


def prune_receipts(days: int = 90, home: Path | None = None) -> int:
    """Delete receipts older than *days*; return how many were removed."""
    root = receipts_dir(home)
    if not root.is_dir():
        return 0
    cutoff = time.time() - max(0, int(days)) * 86400
    removed = 0
    for path in root.glob("*/*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    # Drop month folders left empty.
    for month_dir in root.glob("*"):
        try:
            if month_dir.is_dir() and not any(month_dir.iterdir()):
                month_dir.rmdir()
        except OSError:
            continue
    return removed