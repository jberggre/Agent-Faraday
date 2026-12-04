"""Line-scan editing of one seat inside the ``seats:`` block of config.yaml.

This module deliberately avoids YAML re-dumping so that comments and
whitespace in the original file survive untouched.  It scans only the
lines that belong to the ``seats:`` sub-block (the inner ``seats:`` key
under the top-level ``seats:`` mapping).
"""
from __future__ import annotations

import re
from typing import Any


class SeatsDraftError(Exception):
    """Raised when a seat cannot be edited."""


# ── helpers ────────────────────────────────────────────────────────────────

_SEAT_LINE_RE = re.compile(r"^( {4})(\w+):\s*\{(.*)\}\s*$")


def _parse_flow_map(value: str) -> dict[str, Any]:
    """Parse a YAML flow-style map value into a Python dict."""
    result: dict[str, Any] = {}
    parts: list[str] = []
    depth = 0
    in_quote = False
    quote_char: str | None = None
    current: list[str] = []

    for ch in value:
        if in_quote:
            current.append(ch)
            if ch == quote_char:
                in_quote = False
            continue
        if ch in ('"', "'"):
            in_quote = True
            quote_char = ch
            current.append(ch)
        elif ch == "[":
            depth += 1
            current.append(ch)
        elif ch == "]":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current).strip())

    for part in parts:
        if not part:
            continue
        key, _, val = part.partition(":")
        result[key.strip()] = _coerce(val.strip())
    return result


def _coerce(value: str) -> Any:
    """Coerce a YAML scalar string to its Python type."""
    if value == "true":
        return True
    if value == "false":
        return False
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [i.strip().strip('"').strip("'") for i in inner.split(",")]
    try:
        return int(value)
    except ValueError:
        pass
    if (value.startswith('"') and value.endswith('"')) or \
       (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    return value


def _format_flow_map(d: dict[str, Any]) -> str:
    """Render a Python dict back to a YAML flow-style map string."""
    parts: list[str] = []
    for k, v in d.items():
        if isinstance(v, bool):
            val_str = "true" if v else "false"
        elif isinstance(v, list):
            items = ", ".join(f'"{i}"' for i in v)
            val_str = f"[{items}]"
        elif isinstance(v, str):
            val_str = f'"{v}"'
        else:
            val_str = str(v)
        parts.append(f"{k}: {val_str}")
    return "{" + ", ".join(parts) + "}"


def _find_inner_seats_block(lines: list[str]):
    """Yield (index, line_text) for seat lines inside the inner ``seats:`` block.

    Also yields (last_seat_index,) as a sentinel when the block ends.
    Returns None if no inner seats block is found.
    """
    in_inner_seats = False
    last_seat_idx: int | None = None

    for i, line in enumerate(lines):
        stripped = line.rstrip("\n\r")
        # Indented ``seats:`` marks the start of the inner block.
        if re.match(r"^\s+seats:\s*$", stripped):
            in_inner_seats = True
            continue
        # Top-level ``seats:`` (column 0) — skip past it.
        if re.match(r"^seats:\s*$", stripped):
            continue
        if in_inner_seats:
            m = _SEAT_LINE_RE.match(stripped)
            if m:
                last_seat_idx = i
                yield (i, line, m.group(2), m.group(3))
            elif stripped.strip() and not stripped.startswith(" "):
                # Left column reached — inner seats block ended.
                in_inner_seats = False
                break

    if last_seat_idx is None:
        return None
    yield (last_seat_idx,)


# ── public API ─────────────────────────────────────────────────────────────

def set_seat(
    text: str,
    seat: str,
    *,
    chat: list[str] | None = None,
    delegate: list[str] | None = None,
) -> str:
    """Rewrite only the *seat* line inside the ``seats:`` block.

    Raises ``SeatsDraftError`` for an unknown seat or a seat whose line
    is not a single flow-style map.
    """
    lines = text.splitlines(keepends=True)
    found = False
    for item in _find_inner_seats_block(lines):
        if isinstance(item, tuple) and len(item) == 1:
            # Sentinel — block ended without finding the seat.
            break
        idx, line, name, flow_val = item
        if name == seat:
            d = _parse_flow_map(flow_val)
            if chat is not None:
                d["chat"] = [f"chat:{c}" for c in chat]
            if delegate is not None:
                d["delegate"] = [f"cli:{d_name}" for d_name in delegate]
            m = _SEAT_LINE_RE.match(line.rstrip("\n\r"))
            new_line = f"{m.group(1)}{seat}: {_format_flow_map(d)}\n"
            lines[idx] = new_line
            found = True
            break

    if not found:
        raise SeatsDraftError(f"unknown seat: {seat}")
    return "".join(lines)


def add_seat(
    text: str,
    seat: str,
    *,
    chat: list[str] | None = None,
    delegate: list[str] | None = None,
) -> str:
    """Insert a new *seat* line after the last existing seat in the block."""
    lines = text.splitlines(keepends=True)
    last_seat_idx: int | None = None
    for item in _find_inner_seats_block(lines):
        if isinstance(item, tuple) and len(item) == 1:
            last_seat_idx = item[0]
            break

    if last_seat_idx is None:
        raise SeatsDraftError("no seats found to insert after")

    d: dict[str, Any] = {}
    if chat is not None:
        d["chat"] = [f"chat:{c}" for c in chat]
    if delegate is not None:
        d["delegate"] = [f"cli:{d_name}" for d_name in delegate]
    new_line = f"    {seat}: {_format_flow_map(d)}\n"

    result_lines = lines[: last_seat_idx + 1] + [new_line] + lines[last_seat_idx + 1:]
    return "".join(result_lines)


# ── images block editing ───────────────────────────────────────────────────

_IMAGES_ORDER_RE = re.compile(r"^ {2}order:\s*(.*)$")


def set_images_order(text: str, ids: list[str]) -> str:
    """Rewrite only the ``order: [...]`` line inside the top-level ``images:`` block.

    Raises ``SeatsDraftError`` when there is no ``images:`` block.
    """
    lines = text.splitlines(keepends=True)
    in_images_block = False
    found_order = False

    for i, line in enumerate(lines):
        stripped = line.rstrip("\n\r")

        # Detect the top-level ``images:`` key (column 0).
        if not in_images_block and re.match(r"^images:\s*$", stripped):
            in_images_block = True
            continue

        if in_images_block:
            m = _IMAGES_ORDER_RE.match(stripped)
            if m:
                # Rewrite the order line.
                if ids:
                    items = ", ".join(f'"{i}"' for i in ids)
                    new_line = f"  order: [{items}]\n"
                else:
                    new_line = "  order: []\n"
                lines[i] = new_line
                found_order = True
                break
            # If we hit a non-indented, non-blank line, the images block ended.
            if stripped and not line.startswith(" "):
                in_images_block = False

    if not found_order:
        raise SeatsDraftError("no images block found")

    return "".join(lines)
