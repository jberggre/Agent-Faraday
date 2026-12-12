"""Gate G6: doc-names — refuse docs that name things the code does not have.

A gated step once wrote `FARADAY_CHAT_ID` into docs/OPERATIONS.md while the code
reads `FARADAY_TELEGRAM_CHAT_ID`. Every gate passed, because no gate read docs.
This gate reads the lines a step added to changed `.md` files and checks that
every name the docs add in backticks exists in the code:

- `FARADAY_[A-Z0-9_]+` is an environment variable: it must appear in a `.py`
  file under `faraday_ops/` or `mcp_servers/`.
- `faraday <word>` is a command: `<word>` must appear as `add_parser("<word>"` (the name may be on the next line)
  in a `.py` file under `faraday_ops/`.

Lines marked "[planned]" or "not built" are skipped: AGENTS.md allows design
targets to be labelled as such.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

_ENV_TOKEN = re.compile(r"^FARADAY_[A-Z0-9_]+$")
_CMD_TOKEN = re.compile(r"^faraday ([a-z][a-z0-9-]*)")
_BACKTICK = re.compile(r"`([^`]*)`")
_SKIP_MARKERS = ("[planned]", "not built")
_CODE_DIRS = ("faraday_ops", "mcp_servers")


def _git(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def _added_lines(workspace: Path, base: str, file: str) -> list[str]:
    """The lines the step added to `file`: diff against base, or the whole file when it is new."""
    # Check if the file exists at base
    exists_at_base = _git(workspace, ["cat-file", "-e", f"{base}:{file}"]).returncode == 0
    
    if exists_at_base:
        # File exists at base: only look at the diff
        done = _git(workspace, ["diff", "--unified=0", base, "--", file])
        if done.returncode == 0:
            added: list[str] = []
            for line in done.stdout.splitlines():
                if line.startswith("+") and not line.startswith("+++"):
                    added.append(line[1:])
            return added
        # If diff fails, fall through to reading the file
    
    # Not in git at base (new or untracked): every line of the file counts.
    path = workspace / file
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    return []


def _code_files(workspace: Path) -> list[Path]:
    """Every .py file under faraday_ops/ and mcp_servers/ that exists in the workspace."""
    found: list[Path] = []
    for directory in _CODE_DIRS:
        root = workspace / directory
        if root.is_dir():
            found.extend(sorted(root.rglob("*.py")))
    return found


def _env_known(name: str, code_files: list[Path]) -> bool:
    for path in code_files:
        try:
            if name in path.read_text(encoding="utf-8", errors="replace"):
                return True
        except OSError:
            continue
    return False


def _command_known(word: str, code_files: list[Path]) -> bool:
    # The name may sit on the next line: `sub.add_parser(\n    "site", help=...)`.
    needle = re.compile(r"add_parser\(\s*[\"']" + re.escape(word) + r"[\"']")
    for path in code_files:
        try:
            if needle.search(path.read_text(encoding="utf-8", errors="replace")):
                return True
        except OSError:
            continue
    return False


def doc_names(workspace: Path, base: str, changed: list[str]):
    """Gate G6: every name the changed docs add must exist in the code."""
    from .plan_gates import GateResult

    docs = [f for f in changed if f.endswith(".md")]
    if not docs:
        return GateResult(name="doc-names", ok=True, outcome="doc-names", detail="no doc changes")

    code_files = _code_files(workspace)
    unknown: list[str] = []
    checked = 0

    for doc in docs:
        for line in _added_lines(workspace, base, doc):
            if any(marker in line for marker in _SKIP_MARKERS):
                continue
            for token in _BACKTICK.findall(line):
                token = token.strip()
                if not token:
                    continue
                env = _ENV_TOKEN.match(token)
                if env:
                    checked += 1
                    if not _env_known(token, code_files):
                        unknown.append(f"{token} ({doc})")
                    continue
                cmd = _CMD_TOKEN.match(token)
                if cmd:
                    checked += 1
                    if not _command_known(cmd.group(1), code_files):
                        unknown.append(f"faraday {cmd.group(1)} ({doc})")

    if unknown:
        detail = "names in docs that the code does not have: " + ", ".join(unknown)
        return GateResult(name="doc-names", ok=False, outcome="doc-names", detail=detail)
    return GateResult(name="doc-names", ok=True, outcome="doc-names", detail=f"{checked} names checked")