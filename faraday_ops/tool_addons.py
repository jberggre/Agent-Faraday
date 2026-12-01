"""Which add-ons each AI tool on this computer already has.

Plugins and extensions come from the tool's own list command. Connections come from its settings file, because
the commands that list those start every connection to show whether it works. Nothing is changed or started.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import childenv
from . import config as config_mod
from . import connect_export as ce
from .directories import clean
from .workbench.procs import stop_process_group

TIMEOUT_S = 15.0
MAX_OUTPUT = 400_000
MAX_ITEMS = 300

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")
_NONE = re.compile(r"^\s*No (?:plugins|extensions) installed\b", re.I | re.M)
_MARKED = re.compile(r"^(?P<mark>[✓✔✗✘○×])\s+(?P<name>[A-Za-z0-9@][\w@./-]{0,79})(?:\s+\((?P<version>[^)\s]{1,30})\))?\s*$")
_BULLET = re.compile(r"^\s*[•*-]\s+(?P<name>[A-Za-z0-9@][\w@./-]{0,79})(?:\s+\(v?(?P<version>[^)\s]{1,30})\))?(?P<rest>.*)$")

Item = dict[str, Any]


def _lines(text: str) -> list[str]:
    return _ANSI.sub("", text).replace("\r", "\n").splitlines()


def _item(name: object, on: bool | None, version: object = "") -> Item | None:
    label = clean(name, 80)
    return {"name": label, "on": on, "version": clean(version, 30)} if label else None


def _json_list(text: str) -> list[Item] | None:
    try:
        rows = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(rows, list):
        return None
    out = []
    for row in rows:
        if isinstance(row, dict):
            found = _item(row.get("name") or row.get("id"), row.get("enabled") if isinstance(row.get("enabled"), bool) else None, row.get("version"))
            if found:
                out.append(found)
    return out


def _marked_list(text: str) -> list[Item] | None:
    """Gemini's and Qwen's: a marked name, then indented facts, of which Enabled is one."""
    out: list[Item] = []
    for line in _lines(text):
        head = _MARKED.match(line)
        if head:
            found = _item(head["name"], head["mark"] in "✓✔", head["version"])
            if found:
                out.append(found)
            continue
        state = re.match(r"\s+Enabled \(User\):\s*(true|false)\s*$", line)
        if state and out:
            out[-1]["on"] = state[1] == "true"
    return out if out or _NONE.search("\n".join(_lines(text))) else None


def _bullet_list(text: str) -> list[Item] | None:
    """Copilot's: bullets under "Installed plugins:". What it ships itself is not the person's."""
    out: list[Item] = []
    inside = known = False
    for line in _lines(text):
        if re.match(r"^\S.*:\s*$", line):
            known = True
            inside = line.strip().casefold().startswith("installed")
            continue
        found = _BULLET.match(line)
        if inside and found:
            made = _item(found["name"], "disabled" not in found["rest"].casefold(), found["version"])
            if made:
                out.append(made)
    return out if out or known or _NONE.search("\n".join(_lines(text))) else None


Parser = Callable[[str], list[Item] | None]
LISTS: dict[str, tuple[tuple[str, ...], Parser]] = {
    "copilot": (("copilot", "plugin", "list"), _bullet_list),
    "antigravity": (("agy", "plugin", "list", "--json"), _json_list),
    "gemini": (("gemini", "extensions", "list"), _marked_list),
    "qwen": (("qwen", "extensions", "list"), _marked_list),
    "claude": (("claude", "plugin", "list", "--json"), _json_list),
}
NAMES = {"copilot": "Copilot", "antigravity": "Antigravity", "gemini": "Gemini", "qwen": "Qwen", "claude": "Claude",
         "opencode": "OpenCode", "hermes": "Hermes"}


def _environment() -> dict[str, str]:
    env = childenv.scrubbed()
    for name in [n for n in env if re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|^FARADAY_|^DISPLAY$|^WAYLAND_DISPLAY$|^BROWSER$", n)]:
        del env[name]
    # A tool must not open a browser, draw progress or wait for an answer here.
    return {**env, "TERM": "dumb", "NO_COLOR": "1", "CI": "1", "BROWSER": "true"}


def run(argv: tuple[str, ...], timeout_s: float = TIMEOUT_S) -> tuple[int | None, str]:
    """(exit code, output); None when it was stopped. Started nowhere near a project."""
    with tempfile.TemporaryDirectory(prefix="faraday-list-") as empty:
        process = subprocess.Popen(
            list(argv), cwd=empty, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=_environment(), start_new_session=True,
        )
        said = bytearray()

        def listen() -> None:
            assert process.stdout is not None
            while chunk := process.stdout.read1(65_536):
                said.extend(chunk[: max(0, MAX_OUTPUT - len(said))])  # the rest is read past, not kept

        listener = threading.Thread(target=listen, daemon=True)
        listener.start()
        try:
            code: int | None = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            stop_process_group(process)  # also what it left behind
        listener.join(timeout=2.0)
        return code, bytes(said).decode("utf-8", "replace")


def _plugins(tool: str, runner: Callable[[tuple[str, ...]], tuple[int | None, str]]) -> dict[str, Any]:
    argv, parse = LISTS[tool]
    if shutil.which(argv[0]) is None:
        return {"ok": False, "items": [], "reason": "not installed"}
    try:
        code, text = runner(argv)
    except OSError as exc:
        return {"ok": False, "items": [], "reason": f"could not be started ({type(exc).__name__})"}
    if code is None:
        return {"ok": False, "items": [], "reason": "did not answer in time"}
    if code != 0:
        return {"ok": False, "items": [], "reason": f"its list ended with status {code}"}
    items = parse(text)
    if items is None:
        return {"ok": False, "items": [], "reason": "its list has a form that is not known"}
    return {"ok": True, "items": items[:MAX_ITEMS], "reason": ""}


def _connections(tool: str, home: Path) -> dict[str, Any]:
    target = ce.TARGETS.get(tool)
    if target is None:
        return {"ok": True, "items": [], "reason": ""}
    try:
        text, _mode = ce._read(target.path(home, config_mod.REPO_ROOT), tool)
        section = ce._section(target, target.parse(text or ""))
    except (ce.ExportError, OSError, RecursionError) as exc:
        return {"ok": False, "items": [], "reason": clean(str(exc), 120) or "its settings cannot be read"}
    items = []
    for name, value in section.items():
        off = isinstance(value, dict) and (value.get("disabled") is True or value.get("enabled") is False)
        found = _item(str(name), not off)
        if found:
            items.append({**found, "ours": str(name).startswith(ce.PREFIX)})
    return {"ok": True, "items": items[:MAX_ITEMS], "reason": ""}


def installed(runner: Callable[[tuple[str, ...]], tuple[int | None, str]] = run) -> list[dict[str, Any]]:
    """For each tool here: its plugins and its connections, each with why when it could not be read."""
    tools = [tool for tool in NAMES if shutil.which(LISTS[tool][0][0] if tool in LISTS else tool) is not None]
    plugins: dict[str, dict[str, Any]] = {}

    def ask(tool: str) -> None:
        plugins[tool] = _plugins(tool, runner)

    threads = [threading.Thread(target=ask, args=(tool,), daemon=True) for tool in tools if tool in LISTS]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    none = {"ok": True, "items": [], "reason": ""}
    return [
        {"tool": tool, "name": NAMES[tool], "plugins": plugins.get(tool, none), "connections": _connections(tool, Path.home())}
        for tool in tools
    ]
