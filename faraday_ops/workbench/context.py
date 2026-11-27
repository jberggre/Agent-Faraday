"""What the workbench agent is told before its first step, and what it keeps.

Three things a long coding run needs that a bare prompt does not give it:

- the project's own instructions (`AGENTS.md`, `FARADAY.md`, `CLAUDE.md`),
  read from the workspace root, bounded, and announced so the owner can see
  which ones the agent was given;
- a repository map: the files and their top-level symbols, so the agent can
  find code without listing every directory first. Python is read with `ast`;
  other languages with a few conservative patterns;
- a context window that is never overrun: `fit` compacts the conversation with
  `faraday_ops.compact` before each model call, and then repairs the tool-call
  pairing so a provider never sees a tool reply whose request was dropped.
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import compact as compact_mod

INSTRUCTION_FILES = ("AGENTS.md", "FARADAY.md", "CLAUDE.md")
MAX_INSTRUCTION_CHARS = 16_000
REPO_MAP_CHARS = 6_000
SKIP_DIRS = {
    ".git",
    ".hg",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".superpowers",
}
SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".rb", ".sh"}
_SYMBOL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(class|function|func|fn|def|interface|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.M,
)


def _contained(workspace: Path, path: Path) -> Path | None:
    """`path` resolved, or None when it is missing or resolves outside `workspace`.

    A cloned repository can ship `AGENTS.md -> ~/.ssh/id_ed25519`; what is
    injected into the system prompt must obey the same containment as fs_read.
    """
    try:
        root = Path(workspace).resolve(strict=True)
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return None
    return resolved


def load_instructions(workspace: Path, max_chars: int = MAX_INSTRUCTION_CHARS) -> list[tuple[str, str]]:
    """(file name, text) for each instruction file at the workspace root.

    `max_chars` is shared by all files, so a small context window is not
    filled by instructions before the conversation starts.
    """
    loaded: list[tuple[str, str]] = []
    remaining = max(0, int(max_chars))
    for name in INSTRUCTION_FILES:
        path = _contained(workspace, Path(workspace) / name)
        if path is None:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        limit = min(MAX_INSTRUCTION_CHARS, remaining)
        if limit <= 0:
            break
        if len(text) > limit:
            text = text[:limit] + f"\n[{name} truncated at {limit} characters]"
        remaining -= min(len(text), limit)
        loaded.append((name, text))
    return loaded


def _python_symbols(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            out.append(f"class {node.name}")
            for child in node.body:
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and not child.name.startswith("__"):
                    out.append(f"  def {child.name}")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            out.append(f"def {node.name}")
    return out


def _other_symbols(text: str) -> list[str]:
    return [f"{kind} {name}" for kind, name in _SYMBOL.findall(text)][:40]


def _source_files(workspace: Path) -> list[Path]:
    found: list[Path] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            path = Path(root) / name
            if path.suffix in SOURCE_SUFFIXES and _contained(workspace, path) is not None:
                found.append(path)
        if len(found) > 4000:
            break
    return found


def repo_map(workspace: Path, max_chars: int = REPO_MAP_CHARS) -> str:
    """Files and their top-level symbols, shallow files first, within a budget."""
    files = sorted(_source_files(workspace), key=lambda p: (len(p.relative_to(workspace).parts), str(p)))
    lines: list[str] = []
    used = 0
    omitted = 0
    for path in files:
        try:
            if path.stat().st_size > 400_000:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        symbols = _python_symbols(text) if path.suffix == ".py" else _other_symbols(text)
        block = [str(path.relative_to(workspace))] + [f"  {s}" for s in symbols]
        size = sum(len(line) + 1 for line in block)
        if used + size > max_chars - 60:
            omitted += 1
            continue
        lines.extend(block)
        used += size
    if omitted:
        lines.append(f"[{omitted} more files not shown]")
    return "\n".join(lines)[:max_chars]


def _repair_pairs(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop tool replies without a request, and requests without their replies."""
    answered: set[str] = {
        str(m.get("tool_call_id")) for m in messages if m.get("role") == "tool"
    }
    out: list[dict[str, Any]] = []
    open_ids: set[str] = set()
    for message in messages:
        role = message.get("role")
        if role == "assistant" and message.get("tool_calls"):
            calls = [c for c in message["tool_calls"] if str(c.get("id")) in answered]
            open_ids = {str(c.get("id")) for c in calls}
            if not calls:
                if str(message.get("content") or "").strip():
                    out.append({k: v for k, v in message.items() if k != "tool_calls"})
                continue
            out.append({**message, "tool_calls": calls})
            continue
        if role == "tool":
            if str(message.get("tool_call_id")) not in open_ids:
                continue
            out.append(message)
            continue
        open_ids = set()
        out.append(message)
    return out


STUB_ARGUMENT_CHARS = 2000


def _stub_arguments(message: dict[str, Any]) -> dict[str, Any]:
    """Replace a large tool-call argument blob with a note of its size."""
    calls = []
    changed = False
    for call in message.get("tool_calls") or []:
        function = dict(call.get("function") or {})
        raw = str(function.get("arguments") or "")
        if len(raw) > STUB_ARGUMENT_CHARS:
            function["arguments"] = '{"_pruned": "' + f"{len(raw)} characters of arguments" + '"}'
            changed = True
        calls.append({**call, "function": function})
    return {**message, "tool_calls": calls} if changed else message


def _clip(message: dict[str, Any], chars: int) -> dict[str, Any]:
    body = str(message.get("content") or "")
    if len(body) <= chars:
        return message
    return {**message, "content": body[: max(0, chars)] + f"\n[clipped: {len(body)} characters]"}


def head_count(messages: list[dict[str, Any]], goal: dict[str, Any]) -> int:
    """How many leading messages are the protected head: everything up to the goal.

    `fit` takes a head size, but it also reshapes the list (resumed history goes
    first), so a size computed once at the start goes stale and later points at a
    tool message. Finding the goal by identity each step keeps it right.
    """
    for index, message in enumerate(messages):
        if message is goal:
            return index + 1
    return min(2, len(messages))


def fit(
    messages: list[dict[str, Any]],
    budget: int,
    *,
    summarise: Callable[[list[dict[str, Any]]], str] | None = None,
    keep_head: int = 2,
) -> list[dict[str, Any]]:
    """The conversation, compacted to `budget` tokens with a valid tool pairing.

    `messages[:keep_head]` is the system prompt, any resumed history and the
    current goal. The system prompt and the goal (the last head message) always
    survive; resumed history gives way, oldest first, before the work does. The
    latest tool round is never dropped, only clipped. Nothing here raises: an
    impossible budget degrades to the smallest valid conversation.
    """
    total = compact_mod.total_tokens
    if total(messages) <= budget:
        return messages
    messages = list(messages)
    keep_head = max(1, min(keep_head, len(messages)))
    # Resumed history is the cheapest thing to lose: drop it oldest first
    # while the protected head is more than half the window.
    while keep_head > 2 and total(messages[:keep_head]) > budget // 2:
        del messages[1]
        keep_head -= 1
    # Large write arguments in older calls are the next cheapest.
    last_call = max((i for i, m in enumerate(messages) if m.get("tool_calls")), default=-1)
    messages = [
        _stub_arguments(m) if m.get("tool_calls") and i != last_call else m
        for i, m in enumerate(messages)
    ]
    if total(messages) <= budget:
        return _repair_pairs(messages)
    try:
        result = compact_mod.compact(
            messages, budget, summarise=summarise, keep_head=keep_head, keep_tail=4
        )
        fitted = _repair_pairs(list(result["messages"]))
    except ValueError:
        fitted = _repair_pairs(messages)
    # Then the oldest middle turns go, but never the latest tool round.
    def latest_round_start(rows: list[dict[str, Any]]) -> int:
        for index in range(len(rows) - 1, -1, -1):
            if rows[index].get("tool_calls"):
                return index
        return len(rows)

    while total(fitted) > budget and keep_head < latest_round_start(fitted):
        del fitted[keep_head]
        fitted = _repair_pairs(fitted)
    if total(fitted) > budget:
        # Still too big: clip the bulkiest messages, the system prompt included,
        # so the call fits at all; the goal (last head message) is kept whole.
        goal = min(keep_head, len(fitted)) - 1
        spare = max(200, (budget * compact_mod.CHARS_PER_TOKEN) // max(1, len(fitted)))
        fitted = [m if i == goal else _clip(_stub_arguments(m) if m.get("tool_calls") else m, spare) for i, m in enumerate(fitted)]
    return fitted
