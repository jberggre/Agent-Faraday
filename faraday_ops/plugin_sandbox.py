"""Opt-in out-of-process subprocess sandboxing for third-party plugins."""
from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .plugin_api import Plugin, PluginError, _norm

if TYPE_CHECKING:
    from .plugin_api import PluginHost

DEFAULT_TIMEOUT_S = 15.0
MAX_OUTPUT_BYTES = 262_144
SAFE_ENV_KEYS: tuple[str, ...] = ("PATH", "LANG", "LC_ALL", "TERM", "PYTHONUTF8")


def build_scrubbed_env(
    plugin_name: str,
    *,
    base_env: Mapping[str, str] | None = None,
    extra_sys_path: Sequence[str | Path] = (),
) -> dict[str, str]:
    """Return a clean child environment exposing only safe base vars and this plugin's secrets."""
    source = os.environ if base_env is None else base_env
    env: dict[str, str] = {}
    for key in SAFE_ENV_KEYS:
        val = source.get(key)
        if val is not None:
            env[key] = str(val)

    prefix = f"FARADAY_PLUGIN_{_norm(plugin_name)}__"
    for key, val in source.items():
        if str(key).startswith(prefix) and val is not None:
            env[str(key)] = str(val)

    package_root = str(Path(__file__).resolve().parents[1])
    path_entries: list[str] = [str(p) for p in extra_sys_path if str(p).strip()]
    if package_root not in path_entries:
        path_entries.append(package_root)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(path_entries))
    return env


def build_worker_command(
    spec: str,
    plugin_name: str,
    mode: str,
    *,
    python_exe: str | None = None,
    use_bwrap: bool = False,
) -> list[str]:
    """Build the command argv to invoke the isolated plugin worker, optionally inside bwrap."""
    if mode not in ("manifest", "call"):
        raise PluginError(f"unsupported sandbox worker mode: {mode!r}")
    if ":" not in str(spec or ""):
        raise PluginError("isolated plugin entry point must define a module:attr value")
    base_cmd = [
        python_exe or sys.executable,
        "-m",
        "faraday_ops.plugin_sandbox",
        "--mode",
        mode,
        "--plugin",
        str(plugin_name),
        "--spec",
        str(spec),
    ]
    if not use_bwrap:
        return base_cmd
    bwrap_bin = shutil.which("bwrap")
    if not bwrap_bin:
        raise PluginError("bwrap requested but not installed")
    return [
        bwrap_bin,
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--unshare-net",
        "--die-with-parent",
        "--",
        *base_cmd,
    ]


def _run_worker(
    cmd: list[str],
    env: dict[str, str],
    payload: dict[str, Any],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Execute the worker subprocess with timeout containment and bounded output."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=True,
    )
    raw_in = json.dumps(payload).encode("utf-8")
    try:
        stdout_b, stderr_b = proc.communicate(input=raw_in, timeout=max(0.05, float(timeout_s)))
    except subprocess.TimeoutExpired as exc:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(OSError, ValueError):
            proc.communicate(timeout=2.0)
        raise PluginError(f"isolated plugin timed out after {timeout_s}s") from exc

    if len(stdout_b) > MAX_OUTPUT_BYTES:
        raise PluginError(f"isolated plugin stdout exceeded {MAX_OUTPUT_BYTES} bytes")
    if len(stderr_b) > MAX_OUTPUT_BYTES:
        stderr_b = stderr_b[-MAX_OUTPUT_BYTES:]

    stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
    stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(stdout_text) if stdout_text else {}
    except json.JSONDecodeError as exc:
        detail = stderr_text[-400:] if stderr_text else stdout_text[:200]
        raise PluginError(f"isolated plugin returned invalid JSON: {detail}") from exc

    if proc.returncode != 0 or not isinstance(data, dict) or data.get("ok") is not True:
        err = data.get("error") if isinstance(data, dict) else ""
        detail = str(err or stderr_text[-400:] or f"exit code {proc.returncode}")
        raise PluginError(f"isolated plugin failed: {detail}")
    return data


class SubprocessPluginProxy:
    """Host-side proxy that runs an untrusted plugin in an isolated subprocess."""

    def __init__(
        self,
        name: str,
        spec: str,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        use_bwrap: bool = False,
        base_env: Mapping[str, str] | None = None,
        extra_sys_path: Sequence[str | Path] = (),
        python_exe: str | None = None,
    ) -> None:
        self.name = str(name)
        self.spec = str(spec)
        self.timeout_s = float(timeout_s)
        self.use_bwrap = bool(use_bwrap)
        self._base_env = dict(base_env) if base_env is not None else None
        self._extra_sys_path = tuple(extra_sys_path)
        self._python_exe = python_exe

    def _invoke(self, mode: str, payload: dict[str, Any]) -> dict[str, Any]:
        env = build_scrubbed_env(
            self.name,
            base_env=self._base_env if self._base_env is not None else os.environ,
            extra_sys_path=self._extra_sys_path,
        )
        cmd = build_worker_command(
            self.spec,
            self.name,
            mode,
            python_exe=self._python_exe,
            use_bwrap=self.use_bwrap,
        )
        return _run_worker(cmd, env, payload, timeout_s=self.timeout_s)

    def setup(self, host: PluginHost) -> None:
        """Query the subprocess manifest and register local proxy callables on *host*."""
        resp = self._invoke("manifest", {})
        manifest = resp.get("manifest")
        if not isinstance(manifest, dict):
            raise PluginError("isolated plugin returned malformed manifest")

        for item in manifest.get("tools", ()):
            t_name = str(item["name"])

            def _tool_proxy(_ctx: Any, args: Any, *, _n: str = t_name) -> Any:
                out = self._invoke("call", {"kind": "tool", "name": _n, "args": args})
                return out.get("result")

            host.tool(
                t_name,
                str(item.get("description") or ""),
                dict(item.get("schema") or {}),
                _tool_proxy,
                kind=str(item.get("kind") or "read"),
                plan_cover=bool(item.get("plan_cover", False)),
                multi_target=bool(item.get("multi_target", False)),
            )

        for item in manifest.get("checks", ()):
            c_name = str(item["name"])

            def _check_proxy(*, _n: str = c_name) -> dict[str, Any]:
                out = self._invoke("call", {"kind": "check", "name": _n})
                res = out.get("result")
                return res if isinstance(res, dict) else {"result": res}

            host.health(c_name, _check_proxy)

        for item in manifest.get("commands", ()):
            cmd_name = str(item["name"])

            def _cli_proxy(argv: list[str], *, _n: str = cmd_name) -> int:
                out = self._invoke("call", {"kind": "command", "name": _n, "argv": list(argv)})
                return int(out.get("result", 0))

            host.cli(cmd_name, str(item.get("help") or ""), _cli_proxy)

        for item in manifest.get("goal_sources", ()):
            gs_name = str(item["name"])
            agent_raw = item.get("agent")
            agent_tuple = (str(agent_raw[0]), str(agent_raw[1])) if isinstance(agent_raw, (list, tuple)) and len(agent_raw) == 2 else None

            def _goal_proxy(*args: Any, _n: str = gs_name, **kwargs: Any) -> dict[str, Any]:
                out = self._invoke(
                    "call",
                    {"kind": "goal_source", "name": _n, "args": list(args), "kwargs": kwargs},
                )
                res = out.get("result")
                return res if isinstance(res, dict) else {"result": res}

            host.goal_source(
                gs_name,
                _goal_proxy,
                agent=agent_tuple,
                with_graph=bool(item.get("with_graph", False)),
            )

        for item in manifest.get("config_sections", ()):
            host.config_section(
                str(item["name"]),
                dict(item.get("schema") or {}),
                dict(item.get("defaults") or {}),
            )


class _RecordingHost:
    """Minimal PluginHost clone running inside the isolated subprocess worker."""

    def __init__(self, plugin_name: str) -> None:
        self.plugin = plugin_name
        self.tools: dict[str, dict[str, Any]] = {}
        self.checks: dict[str, dict[str, Any]] = {}
        self.commands: dict[str, dict[str, Any]] = {}
        self.goal_sources: dict[str, dict[str, Any]] = {}
        self.config_sections: dict[str, dict[str, Any]] = {}

    def tool(
        self,
        name: str,
        description: str,
        schema: dict[str, Any],
        handler: Any,
        kind: str = "read",
        preview: Any = None,
        *,
        plan_cover: bool = False,
        multi_target: bool = False,
    ) -> None:
        del preview
        self.tools[name] = {
            "meta": {
                "name": name,
                "description": description,
                "schema": dict(schema),
                "kind": kind,
                "plan_cover": bool(plan_cover),
                "multi_target": bool(multi_target),
            },
            "handler": handler,
        }

    def health(self, name: str, fn: Any) -> None:
        self.checks[name] = {"meta": {"name": name}, "fn": fn}

    def cli(self, name: str, help_text: str, handler: Any, *, policy: Any = None) -> None:
        del policy
        self.commands[name] = {"meta": {"name": name, "help": help_text}, "handler": handler}

    def goal_source(
        self,
        name: str,
        measure_fn: Any,
        agent: tuple[str, str] | None = None,
        *,
        with_graph: bool = False,
    ) -> None:
        self.goal_sources[name] = {
            "meta": {
                "name": name,
                "agent": list(agent) if agent else None,
                "with_graph": bool(with_graph),
            },
            "measure": measure_fn,
        }

    def config_section(
        self,
        name: str,
        schema: dict[str, Any],
        defaults: dict[str, Any] | None = None,
    ) -> None:
        self.config_sections[name] = {
            "meta": {"name": name, "schema": dict(schema), "defaults": dict(defaults or {})},
        }

    def secret(self, name: str) -> str | None:
        key = f"FARADAY_PLUGIN_{_norm(self.plugin)}__{_norm(name)}"
        return os.environ.get(key) or None

    def manifest(self) -> dict[str, Any]:
        return {
            "tools": [v["meta"] for v in self.tools.values()],
            "checks": [v["meta"] for v in self.checks.values()],
            "commands": [v["meta"] for v in self.commands.values()],
            "goal_sources": [v["meta"] for v in self.goal_sources.values()],
            "config_sections": [v["meta"] for v in self.config_sections.values()],
        }


def _load_plugin_from_spec(spec: str) -> Plugin:
    if ":" not in spec:
        raise PluginError(f"invalid plugin spec {spec!r}")
    mod_name, attr_path = spec.split(":", 1)
    mod = importlib.import_module(mod_name)
    obj: Any = mod
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    if not isinstance(obj, Plugin):
        raise PluginError("isolated entry point did not resolve to a faraday_ops.plugin_api.Plugin")
    return obj


def _worker_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Faraday isolated plugin worker")
    parser.add_argument("--mode", choices=("manifest", "call"), required=True)
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--spec", required=True)
    args = parser.parse_args(argv)

    try:
        plugin = _load_plugin_from_spec(args.spec)
        host = _RecordingHost(args.plugin)
        plugin.setup(host)  # type: ignore[arg-type]

        if args.mode == "manifest":
            print(json.dumps({"ok": True, "manifest": host.manifest()}))
            return 0

        raw = sys.stdin.read(MAX_OUTPUT_BYTES + 1)
        if len(raw.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise PluginError("request payload exceeded limit")
        payload = json.loads(raw) if raw.strip() else {}
        kind = str(payload.get("kind") or "")
        target = str(payload.get("name") or "")

        if kind == "tool":
            result = host.tools[target]["handler"](None, payload.get("args"))
        elif kind == "check":
            result = host.checks[target]["fn"]()
        elif kind == "command":
            result = int(host.commands[target]["handler"](list(payload.get("argv") or [])))
        elif kind == "goal_source":
            result = host.goal_sources[target]["measure"](
                *list(payload.get("args") or ()),
                **dict(payload.get("kwargs") or {}),
            )
        else:
            raise PluginError(f"unknown invocation kind {kind!r}")

        print(json.dumps({"ok": True, "result": result}))
        return 0
    except BaseException as exc:  # noqa: BLE001 - isolate worker failures cleanly
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(_worker_main())
