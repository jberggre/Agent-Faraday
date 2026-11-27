"""Recover tool calls a local model wrote as text instead of a native call.

Small and quantised local models often answer a tool-enabled request with the
call written out: a Hermes/Qwen ``<tool_call>`` tag, or a fenced JSON block,
sometimes with single quotes or trailing commas. Treating that as a final
answer ends the run with the model's plan unexecuted. This module turns those
forms back into calls - only for tools the registry actually offers, and only
from a tag or a fence, never from JSON that merely appears in prose.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterable
from typing import Any

_TAG = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
_FENCE = re.compile(r"```(?:json|tool_call|tool)?\s*\n?(\{.*?\})\s*```", re.S)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")

NAME_KEYS = ("name", "tool", "tool_name", "function")
# A fenced block is a call only when the reply is little more than the block: a
# final answer that shows an example command is prose, not a request to run it.
# A `<tool_call>` tag is explicit and is recovered wherever it appears.
FENCE_PROSE_LIMIT = 160
ARG_KEYS = ("arguments", "args", "parameters", "input")


def _loads(raw: str) -> Any:
    """JSON first, then the common slips: trailing commas, single quotes."""
    text = raw.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    cleaned = _TRAILING_COMMA.sub(r"\1", text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    try:
        # Python literal syntax covers single quotes and True/False/None.
        value = ast.literal_eval(cleaned)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    return value if isinstance(value, dict | list) else None


def _as_call(value: Any, tools: set[str]) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    name = ""
    for key in NAME_KEYS:
        candidate = value.get(key)
        if isinstance(candidate, dict):  # {"function": {"name": ..., "arguments": ...}}
            return _as_call(candidate, tools)
        if isinstance(candidate, str) and candidate.strip():
            name = candidate.strip()
            break
    if name not in tools:
        return None
    arguments: Any = {}
    for key in ARG_KEYS:
        if key in value:
            arguments = value[key]
            break
    if isinstance(arguments, str):
        arguments = _loads(arguments) or {}
    if not isinstance(arguments, dict):
        return None
    return {"name": name, "arguments": arguments}


def recover(text: str, tools: Iterable[str]) -> tuple[str, list[dict[str, Any]]]:
    """(remaining prose, calls). No recognisable call leaves the text untouched."""
    names = set(tools)
    if not text or not names:
        return text, []
    for pattern in (_TAG, _FENCE):
        matches = list(pattern.finditer(text))
        if not matches:
            continue
        calls: list[dict[str, Any]] = []
        for match in matches:
            value = _loads(match.group(1))
            for item in value if isinstance(value, list) else [value]:
                call = _as_call(item, names)
                if call is not None:
                    calls.append(call)
        if calls:
            prose = pattern.sub("", text).strip()
            prose = re.sub(r"[ \t]*\n{2,}", "\n", prose).strip()
            if pattern is _FENCE and len(prose) > FENCE_PROSE_LIMIT:
                return text, []
            return prose, calls
    return text, []
