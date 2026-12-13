"""Workspace-rooted tools for the bounded workbench runtime.

Every path is resolved under one workspace root *after* symlink resolution. A
tool never receives a shell string it can reinterpret: shell calls are argv,
``shell=True`` is refused, and the existing session deny list is checked before
anything runs. Results are bounded before they reach an event or a model.
"""

from __future__ import annotations

import json
import shlex
import shutil  # noqa: F401 - tests patch tools.shutil
import subprocess  # noqa: F401 - tests patch tools.subprocess
import sys  # noqa: F401 - tests patch tools.sys
import time
from dataclasses import replace
from typing import Any

from .. import commitments as commitments_mod  # noqa: F401 - used via t. in tool_specs
from .. import offload as offload_mod  # noqa: F401 - tests patch tools.offload_mod
from . import egress_run
from . import sandbox as sandbox_mod
from .procs import MAX_PROCS, BoundedCapture, ProcessTable, ProcError, stop_process_group  # noqa: F401 - used via t. in tool_specs
from .tools_base import (  # noqa: F401 - also the names other modules import from here
    _bounded,
    _bounded_data,
    _bounded_ends,
    _fail,
    MAX_OUTPUT,
    PRIVATE_DENIED_TOOLS,
    protected_reason,
    test_timeout_s,
    _schema,
    ToolContext,
    ToolError,
    ToolPreview,
    ToolResult,
    ToolSpec,
)
from .page_look import page_look as _page_look  # noqa: F401 - used via t. in tool_specs
from .tools_web import _web_fetch, _web_search  # noqa: F401 - used via t. in tool_specs
from .tools_git import (  # noqa: F401 - used via t. in tool_specs
    _git_call,
    _git,
    _git_status,
    _git_diff,
    _git_commit_paths,
    _git_identity,
    _git_commit,
    _git_log,
    GIT_SAFE,
    _ATTRIBUTION,
    _COMMIT_OPTIONS,
)
from .tools_delegate import (  # noqa: F401 - used via t. in tool_specs
    _delegate_args,
    _delegate_importance,
    _delegate_roster,
    _delegate_config,
    _delegate_task_text,
    _delegate_preview,
    _delegate_run_cfg,
    _leftover_note,
    _delegate,
    _private_refusal,
)
from .tools_fs import (  # noqa: F401
    MAX_FILE_BYTES,
    MAX_SEARCH_RESULTS,
    SEARCH_SKIP,
    _READER,
    _READER_HINT,
    _CONFLICT,
    GLOB_LIMIT,
    TODO_MARK,
    _preview_diff,
    _read_text,
    _write_atomic,
    _fs_list,
    _digest,
    _remember,
    _require_read,
    _fs_read,
    _fs_search,
    _write_target,
    _write_preview,
    _undefined_names,
    _diagnostics,
    _written,
    _fs_write,
    _indent,
    _replace_once,
    _patch_preview,
    _fs_patch,
    _multi_preview,
    _fs_multi_edit,
    _fs_glob,
    _todo_write,
    _site_target,
    _site_preview_text,
    _site_create,
)
from .tools_assist import (  # noqa: F401
    _skill_load,
    _agent_spawn,
    _quick_help_args,
    _quick_help,
    _quick_help_preview,
    _image_generate_args,
    _image_generate,
    _image_generate_preview,
)
from .tools_shell import (  # noqa: F401
    SAFE_ENV_NAMES,
    SHELLS,
    _SHELL_BUILTINS,
    _BUILTINS_THAT_WORK_AS_PROGRAMS,
    _SHELL_OPERATORS,
    _OPERATORS_AS_DATA,
    TEST_COMMANDS,
    PROC_READ_WAIT_S,
    _argv,
    _shell_env,
    _run_argv,
    _quarantine_root,
    _quarantine,
    _capture_text,
    _run_argv_unscanned,
    _shell_with_command,
    _refuse_shell_syntax_in_argv,
    _shell_argv,
    _shell_run,
    _test_run,
    _procs,
    _proc_start,
    _proc_read,
    _proc_stop,
)
from .tools_ops import (  # noqa: F401
    COMMITMENT_TITLE_LIMIT,
    COMMITMENT_DETAIL_LIMIT,
    COMMITMENT_DUE_LIMIT,
    OPS_LINE,
    IMAGE_MAGIC,
    MAX_IMAGE_BYTES,
    _mcp_find,
    _mcp_call,
    _memory_note,
    _mail_draft,
    _memory_read,
    _commitment_add,
    _commitment_list,
    _short,
    _count_arg,
    _tail_json_lines,
    _owner_queue,
    _made_things,
    _put_for_review,
    _preview_put_for_review,
    _journal_tail,
    _telegram_sent,
    _ops_status,
    vision_enabled,
    _image_mime,
    _fs_view_image,
    _ask_owner,
    _session_search,
)


def _specs() -> dict[str, ToolSpec]:
    from .tool_specs import build_specs
    return build_specs()


class ToolRegistry:
    def __init__(self) -> None:
        self._specs = _specs()

    def specs(self, agent: str = "") -> list[ToolSpec]:
        del agent
        return list(self._specs.values())

    def spec(self, name: str) -> ToolSpec:
        spec = self._specs.get(name)
        if spec is None:
            raise ToolError(f"unknown tool {name!r}")
        return spec

    def preview(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolPreview:
        spec = self.spec(name)
        if not isinstance(args, dict):
            raise ToolError("tool arguments must be an object")
        if spec.preview is not None:
            return spec.preview(ctx, args)
        if spec.kind == "delegate":
            if name == "quick_help":
                return _quick_help_preview(ctx, args)
            return _delegate_preview(ctx, args)
        if spec.kind == "write":
            if name == "git_commit":
                paths, message = _git_commit_paths(ctx, args, preview=True)
                preview_text = "\n".join(f"+ {path}" for path in paths)
                preview_text += f"\n\ncommit message:\n{message}"
                return ToolPreview(
                    "write",
                    ", ".join(paths),
                    preview_text,
                    reason="git_commit would stage these paths and create a commit",
                )
            if name == "site_create":
                _, target, _ = _site_target(ctx, args)
                return ToolPreview(
                    "write",
                    str(target.relative_to(ctx.workspace)),
                    _site_preview_text(ctx, target),
                    reason="site_create would create these files and register the site",
                )
            if name == "commitment_add":
                title = str(args.get("title") or "").strip()
                due_at = str(args.get("due_at") or "").strip()
                target = f"{title}{f' (due {due_at})' if due_at else ''}" or "commitments ledger"
                return ToolPreview(
                    "write",
                    target,
                    reason="commitment_add would add this line to the private commitments ledger",
                )
            if name == "put_for_review":
                return _preview_put_for_review(ctx, args)
            if name == "fs_write":
                path, before, after = _write_preview(ctx, args)
            elif name == "fs_multi_edit":
                path, before, after = _multi_preview(ctx, args)
            else:
                path, before, after = _patch_preview(ctx, args)
            return ToolPreview(
                "write",
                str(path.relative_to(ctx.workspace)),
                _preview_diff(path, before, after),
                reason=f"{name} would change this file",
            )
        if spec.kind == "shell":
            argv = (
                _shell_argv(ctx, args)
                if name in ("shell_run", "proc_start")
                else TEST_COMMANDS[str(args.get("check") or "")](ctx)
            )
            network = bool(args.get("network")) and name in ("shell_run", "proc_start")
            where = sandbox_mod.describe(ctx.sandbox, network)
            if (found := egress_run.for_call(ctx.cfg, name, args)) is not None:
                if ctx.sandbox == "off":
                    raise ToolError("site limits need the sandbox, which is off, so this command gets no network")
                where = f"sandbox: {ctx.sandbox}, network on: only {found.words()}"
            return ToolPreview(
                "shell",
                argv[2] if argv[:2] == ["bash", "-c"] else shlex.join(argv),
                command=tuple(argv),
                reason=f"{name} would run this ({where})",
            )
        if name == "web_fetch":
            # The URL is what is approved: a query string can carry data out.
            return ToolPreview(
                "network",
                str(args.get("url") or "").strip(),
                reason="web_fetch would fetch this URL from the host (not sandboxed)",
            )
        if name == "web_search":
            return ToolPreview(
                "network",
                f"search: {str(args.get('query') or '').strip()}",
                reason="web_search would send this query to a search engine from the host",
            )
        if name == "memory_note":
            return ToolPreview(
                "network",
                f"{args.get('file') or 'MEMORY.md'}: {str(args.get('note') or '').strip()}",
                reason="memory_note would add this line to the persistent memory injected into every prompt",
            )
        if name == "mcp_call":
            tool = str(args.get("tool") or "").strip()
            arguments = args.get("arguments") or {}
            compact = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
            return ToolPreview(
                "network",
                f"{tool} {compact}",
                reason="mcp_call would call this MCP tool with these arguments",
            )
        return ToolPreview(spec.kind, str(args.get("path") or args.get("tool") or name))

    def call(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        started = time.perf_counter()
        try:
            spec = self.spec(name)
            if not isinstance(args, dict):
                raise ToolError("tool arguments must be an object")
            refused = _private_refusal(ctx, name, args)
            if refused:
                raise ToolError(refused)
            if spec.kind == "delegate" and getattr(ctx, "private", False):
                raise ToolError(f"{name} is not available in a private run")
            result = spec.handler(ctx, args)
        except ToolError as exc:
            return ToolResult(
                False,
                error=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - a tool crash must become a visible refusal
            return ToolResult(
                False,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        if not result.ok and spec.kind == "shell" and _READER.search(f"{result.output}\n{result.error}"):
            result = replace(result, output=f"{result.output}\n[{_READER_HINT}]")
        output, truncated = _bounded(result.output, ctx.max_output)
        return ToolResult(
            result.ok,
            output=output,
            error=result.error,
            exit_code=result.exit_code,
            duration_ms=result.duration_ms
            or int((time.perf_counter() - started) * 1000),
            truncated=result.truncated or truncated,
            data=_bounded_data(result.data, ctx.max_output),
            image=result.image,
        )

    def tool_definitions(
        self,
        cfg: dict[str, Any] | None = None,
        *,
        private: bool = False,
        screen_available: bool = False,
    ) -> list[dict[str, Any]]:
        workbench = (cfg or {}).get("workbench") or {}
        delegate_config = workbench.get("delegate") or {} if isinstance(workbench, dict) else {}
        delegate_enabled = (
            delegate_config.get("enabled", True)
            if isinstance(delegate_config, dict)
            else True
        )
        defs = [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description + (_delegate_roster(cfg) if spec.name == "delegate" else ""),
                    "parameters": spec.schema,
                },
            }
            for spec in self.specs()
            if (spec.name != "delegate" or delegate_enabled)
            and (not spec.name.startswith("screen_") or (private and screen_available))
            and not (private and (spec.name in PRIVATE_DENIED_TOOLS or spec.kind == "network"))
        ]
        if egress_run.enabled(cfg):
            lent = egress_run.keyed_sites(cfg)
            about = "With network: the only sites the command may reach, such as pypi.org." + (
                f" For {', '.join(lent[:10])} ask for http://… (plain http) and the owner's key is added on the way; "
                "never put a key in a command." if lent else ""
            )
            for item in defs:
                if item["function"]["name"] in egress_run.TOOLS:
                    schema = item["function"]["parameters"]
                    item["function"]["parameters"] = {
                        **schema,
                        "properties": {
                            **schema["properties"],
                            "sites": {
                                "type": "array", "items": {"type": "string"}, "description": about,
                            },
                        },
                    }
        # Place delegate at index 0 so smaller orchestrators see the build workhorse before fs_write.
        defs.sort(key=lambda item: 0 if item["function"]["name"] == "delegate" else 1)
        return defs
