"""Tool-running and claim-check methods, moved out of runtime.py.

This is a move, not a rewrite: every method keeps its name and its exact body.
The mixin is listed as a base class of AgentRuntime, so the methods bind to the
same instance attributes they always did.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import connectors as connectors_mod
from .. import hooks as hooks_mod
from .. import config as config_mod
from .. import session as session_mod
from .. import skills as skills_mod
from ..safety import gate as _gate_mod
from ..safety.approvals import verify_approval_digest
from ..safety.protected_paths import secret_read_reason
from . import agentdefs as agentdefs_mod
from . import argshape
from . import claims as claims_mod
from . import context as context_mod
from . import convtree
from . import failure as failure_mod
from . import invented as invented_mod
from . import pace as pace_mod
from . import rules as rules_mod

from . import toolrepair
from . import unused as unused_mod
from .model import ModelReply
from .reasoning import strip_reasoning
from .runtime_common import HANDOFF_TOOLS, HISTORY_SUMMARY_CHARS, _only_a_service
from .store import _now
from .tools import ToolContext, ToolError, ToolPreview, ToolRegistry, ToolResult

if TYPE_CHECKING:
    from .runtime import _Control


class _ToolingMixin:
    """Tool execution, claim checking and history summarisation."""
    def _skill_catalogue(self, limit: int = 3000) -> str:
        try:
            rows = skills_mod.list_skills(self.cfg)
        except Exception:  # noqa: BLE001 - a broken skill tree must not stop a run
            return ""
        lines: list[str] = []
        used = 0
        for skill in rows:
            line = f"- {skill.name}: {skill.description[:200]}"
            if used + len(line) > limit:
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def _tool_hook(
        self, control: _Control, event: str, name: str, args: dict[str, Any], result: ToolResult | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "hook_event_name": "PreToolUse" if event == "pre_tool" else "PostToolUse",
            "tool_name": name,
            "tool_input": args,
            "cwd": str(control.workspace),
            "session_id": control.session_id,
            "run_id": control.run_id,
        }
        if result is not None:
            payload["tool_response"] = result.as_dict()
        # Hooks run from Faraday's own checkout, never the agent's workspace: a
        # relative hook path must not resolve to a file the agent can write.
        return hooks_mod.run(self.cfg, event, payload, cwd=config_mod.REPO_ROOT)

    def _subagent(
        self,
        control: _Control,
        registry: ToolRegistry,
        parent: ToolContext,
        prompt: str,
        max_steps: int,
        window: int,
        definition: Any = None,
    ) -> str:
        """A read-only helper loop with its own context, answering one question.

        It shares the run's model, lease, sandbox, hooks and budgets: each of its
        model calls is a step of the run, its tokens are the run's tokens, the
        run's deadline stops it, its context is fitted like the parent's, and its
        tool calls are published (marked `subagent`). It sees only read tools
        and cannot spawn again.
        """
        definitions = [
            d
            for d in registry.tool_definitions(parent.cfg, private=parent.private)
            if registry.spec(d["function"]["name"]).kind == "read"
            and d["function"]["name"] not in agentdefs_mod.NOT_FOR_SUBAGENTS
            and (definition is None or d["function"]["name"] in definition.tools)
        ]
        allowed = {d["function"]["name"] for d in definitions}
        sub_ctx = ToolContext(
            control.workspace,
            session_mod.Session(mode="plan", perms="manual"),
            project=parent.project,
            timeout_s=self.tool_timeout_s,
            max_output=self.max_output,
            cancel=control.cancel,
            agent=control.request.agent,
            mcp=parent.mcp,
            sandbox=parent.sandbox,
            cfg=parent.cfg,
            store=parent.store,
            private=parent.private,
            subagent=True,
            readonly_paths=control.request.readonly_paths,
            seat_helpers=parent.seat_helpers,
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": "You are a read-only research sub-agent inside Faraday's workbench. "
                "Use the read tools to answer the question, then reply with a concise answer "
                "and the file paths that support it. You cannot change anything."
                + (f"\n\n{agentdefs_mod.untrusted(definition)}" if definition is not None else ""),
            },
            {"role": "user", "content": prompt},
        ]
        runtime_s = control.runtime_s or self.runtime_s
        self.bus.publish(control.run_id, "run.subagent", {"prompt": prompt[:2000], "state": "started"})
        for step in range(self.SUBAGENT_STEPS):
            if control.cancel.is_set() or control.budget_blocked:
                return "sub-agent stopped: the run was cancelled or ran out of budget"
            if control.steps >= max_steps or time.monotonic() - control.started >= runtime_s:
                return "sub-agent stopped: the run's step or time budget is spent"
            control.steps += 1
            self._wait_for_owner(control)
            messages = context_mod.fit(messages, window)
            reply = self._giving_way(
                control, lambda stop: control.model.chat(messages, definitions, should_cancel=stop)
            )
            reply = ModelReply(
                strip_reasoning(reply.text),
                reply.tool_calls,
                reply.usage,
                reply.truncated,
            )
            for key in ("prompt", "completion"):
                control.usage[key] += int((reply.usage or {}).get(key) or 0)
            if not reply.tool_calls and reply.text:
                _, recovered = toolrepair.recover(reply.text, allowed)
                if recovered:
                    reply = ModelReply("", recovered, reply.usage)
            if not reply.tool_calls:
                self.bus.publish(control.run_id, "run.subagent", {"state": "done", "steps": step + 1})
                return reply.text or "sub-agent returned no answer"
            ids = [f"sub-{step}-{n}" for n in range(len(reply.tool_calls))]
            assert all(re.fullmatch(r"[a-zA-Z0-9_-]+", call_id) for call_id in ids)
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.text,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": call.get("name"),
                                "arguments": json.dumps(call.get("arguments") or {}),
                            },
                            **({"extra_content": call["extra_content"]} if call.get("extra_content") else {}),
                        }
                        for call_id, call in zip(ids, reply.tool_calls, strict=True)
                    ],
                }
            )
            for call_id, call in zip(ids, reply.tool_calls, strict=True):
                name = str(call.get("name") or "")
                args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
                decision = None
                if name in allowed:
                    # The parent's session rules (and the code deny list) apply
                    # to the sub-agent's reads exactly as to the parent's.
                    try:
                        preview = registry.preview(name, args, sub_ctx)
                        decision = parent.session.check(
                            registry.spec(name).kind, preview.target
                        )
                    except Exception as exc:  # noqa: BLE001 - an invalid call is returned to the model
                        decision = session_mod.Decision(False, reason=f"{type(exc).__name__}: {exc}")
                if name not in allowed:
                    result = ToolResult(False, error=f"{name} is not available to a read-only sub-agent")
                elif decision is not None and not decision.allowed:
                    result = ToolResult(False, error=decision.reason or "refused by session policy")
                else:
                    pre = self._tool_hook(control, "pre_tool", name, args)
                    if pre["blocked"]:
                        result = ToolResult(False, error=pre["message"])
                    else:
                        result = registry.call(name, args, sub_ctx)
                        self._tool_hook(control, "post_tool", name, args, result)
                self._publish_tool(control, name, args, result, None, subagent=True)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": result.output or result.error,
                    }
                )
        return f"sub-agent stopped after {self.SUBAGENT_STEPS} steps without an answer"

    def _summariser(self, control: _Control):
        """Summarise dropped turns with the run's own model, without streaming."""

        def summarise(turns: list[dict[str, Any]]) -> str:
            transcript = "\n".join(
                f"{m.get('role')}: {str(m.get('content') or '')[:2000]}" for m in turns
            )
            reply = control.model.chat(
                [
                    {
                        "role": "system",
                        "content": "Summarise this agent work log in under 200 words: "
                        "what was done, what was learned, what is still open.",
                    },
                    {"role": "user", "content": transcript[:24_000]},
                ],
                [],
                should_cancel=control.cancel.is_set,
            )
            return reply.text

        return summarise

    def _execute_tool(
        self,
        control: _Control,
        ctx: ToolContext,
        registry: ToolRegistry,
        call: dict[str, Any],
    ) -> ToolResult | None:
        name = str(call.get("name") or "").strip()
        args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        args = argshape.repair(name, args, sandboxed=ctx.sandbox != "off")
        is_screen = name.startswith("screen_")
        try:
            spec = registry.spec(name)
            if name == "mcp_call" and (why := self._no_such_tool(args)):
                raise ToolError(why)
        except Exception as exc:  # noqa: BLE001 - an invalid tool call is returned to the model
            result = ToolResult(False, error=f"{type(exc).__name__}: {exc}")
            self._publish_tool(control, name, args, result, None)
            return result
        # Gate pipeline — every tool call goes through check_tool_call.
        gate_result = _gate_mod.check_tool_call(
            getattr(self, "cfg", None),
            tool=name,
            kind=spec.kind,
            arguments=args,
            original_request=control.request.prompt if control.request else "",
            primary_model=control.request.model if control.request else "",
            verifier_call=self.gate_verifier,
        )
        if not gate_result.allowed:
            result = ToolResult(False, error=gate_result.reason)
            self._publish_tool(control, name, args, result, None)
            return ToolResult(False, error=gate_result.reason)
        # Gate says the call needs owner approval — route through the existing
        # approval path; never auto-allow.
        try:
            preview = registry.preview(name, args, ctx)
        except Exception as exc:  # noqa: BLE001 - an invalid tool call is returned to the model
            result = ToolResult(False, error=f"{type(exc).__name__}: {exc}")
            self._publish_tool(control, name, args, result, None)
            return result
        if name == "web_search" and ctx.refused.get("web_search"):
            # Already refused in this run: say so again, with no approval for a call that cannot answer.
            result = ToolResult(False, error=ctx.refused["web_search"])
            self._publish_tool(control, name, args, result, preview)
            return result
        if spec.kind == "delegate":
            from . import delegate as delegate_mod

            decision = delegate_mod.policy(ctx.session, preview.target)
        else:
            decision = ctx.session.check(spec.kind, preview.target)
        if not decision.allowed:
            result = ToolResult(False, error=decision.reason)
            self._publish_tool(control, name, args, result, None)
            # Plan mode is read-only by design, not a violation: tell the model and let
            # it answer from what it read. Three in one run is a loop, and ends it.
            if decision.rule == "mode.plan" and control.plan_refusals < 2:
                control.plan_refusals += 1
                return ToolResult(
                    False,
                    error=f"{decision.reason}. This run is read-only: do not retry, answer "
                    "from what you can read and say what would need a normal run.",
                )
            # Asking about a system service is an easy mistake with a good answer: refused, said, and
            # the run goes on. Once; anything else that is refused, or a second time, ends it.
            if not control.service_refused and _only_a_service(decision, preview.target):
                control.service_refused = True
                return ToolResult(
                    False,
                    error=f"{decision.reason}. It was not run. Do not retry it: answer without it, and give the "
                    "owner any command they should run themselves.",
                )
            self._finish(control, "failed", f"policy_refused: {decision.reason}")
            return None
        if control.budget_blocked:
            self._finish(control, "failed", control.budget_blocked)
            return None
        screen_preview: dict[str, Any] | None = None
        if is_screen:
            from . import screen_tools

            screen_state = control.screen_state
            if screen_state is None:
                result = ToolResult(
                    False,
                    error="Screen tools are unavailable for this run.",
                )
                self._publish_tool(control, name, args, result, preview)
                return result
            if control.screen_disabled_reason:
                result = ToolResult(False, error=control.screen_disabled_reason)
                self._publish_tool(control, name, args, result, preview)
                return result
            try:
                needs_approval = screen_tools.requires_approval(ctx, name, args)
                if needs_approval:
                    screen_preview = screen_tools.prepare_approval(ctx, name, args)
                    preview = ToolPreview(
                        "screen",
                        screen_preview["target"],
                        screen_preview["diff"],
                        reason=screen_preview["reason"],
                    )
            except Exception as exc:  # noqa: BLE001 - malformed screen calls fail closed
                result = ToolResult(False, error=str(exc))
                self._publish_tool(control, name, args, result, preview)
                return result
        else:
            pre = self._tool_hook(control, "pre_tool", name, args)
            if pre["blocked"]:
                # A hook vetoes one call, the way a refusal would: the model hears
                # why and the run goes on.
                result = ToolResult(False, error=pre["message"])
                self._publish_tool(control, name, args, result, preview)
                return result
        if name == "ask_owner":
            return self._ask_owner(control, name, args, preview)
        if is_screen and screen_preview is not None:
            outcome = self._request_approval(
                control,
                name,
                args,
                preview,
                ctx.sandbox,
                kind="screen",
                screen_preview=screen_preview,
            )
            if outcome != "approved":
                return None
            if (mismatch := self._verify_last_approval_digest(control, name, args, preview, "screen")) is not None:
                return mismatch
            from . import screen_tools

            screen_tools.authorize_action(ctx)
        elif spec.kind != "read" or gate_result.needs_approval or secret_read_reason(args):
            # The gate's outward check can hold even a read, and a secret file's always asks.
            outcome = self._request_approval(control, name, args, preview, ctx.sandbox)
            if outcome == "skipped":
                # Network-specific guidance for shell_run/proc_start with network:true
                _network_tool = name in ("shell_run", "proc_start") and bool(args.get("network"))
                if _network_tool:
                    _error_msg = (
                        "declined: this call needs an approval that was not given. "
                        "If the command does not need the "
                        "network (a local script, a test run, a build), run it again with network "
                        "false or omitted; otherwise continue without it and say what you could not do."
                    )
                else:
                    _error_msg = (
                        "declined: this call needs an approval that was not given. Do not retry "
                        "it; continue without it, or finish and say what you could not do."
                    )
                result = ToolResult(False, error=_error_msg)
                self._publish_tool(control, name, args, result, preview)
                return result
            if outcome != "approved":
                return None
            if (mismatch := self._verify_last_approval_digest(control, name, args, preview, preview.action)) is not None:
                return mismatch
        if spec.kind != "read":
            self._mood(control, "working")
        handoff = name in HANDOFF_TOOLS
        if handoff:
            self.bus.publish(control.run_id, "run.handoff", {"tool": name, "state": "started"})
        try:
            result = registry.call(name, args, ctx)
        finally:
            if handoff:
                self.bus.publish(control.run_id, "run.handoff", {"tool": name, "state": "done"})
        if not is_screen:
            self._tool_hook(control, "post_tool", name, args, result)
        if is_screen and control.screen_state is not None:
            for approval_id, path in list(control.screen_approval_paths.items()):
                if path == (screen_preview or {}).get("picture_path"):
                    control.screen_approval_paths.pop(approval_id, None)
        self._publish_tool(control, name, args, result, preview)
        if control.rules is not None and result.ok and name in rules_mod.FILE_TOOLS:
            note = ""
            with contextlib.suppress(Exception):  # a rule must not stop a run
                note = control.rules.note(ctx.resolve(args.get("path")).relative_to(ctx.workspace).as_posix())
            if note:
                result = replace(result, output=f"{result.output}{note}")
        if control.budget_blocked:
            self._finish(control, "failed", control.budget_blocked)
            return None
        if control.cancel.is_set() or (result.data or {}).get("cancelled"):
            self._finish(control, "cancelled", control.cancel_reason)
            return None
        return result

    def _verify_last_approval_digest(
        self,
        control: _Control,
        name: str,
        args: dict[str, Any],
        preview: ToolPreview,
        approval_kind: str,
    ) -> ToolResult | None:
        """Fail closed before execution if the action changed after approval was requested."""
        approval_id = str(getattr(control, "last_approval_id", "") or "")
        if not approval_id:
            return None
        control.last_approval_id = ""
        if getattr(self, "store", None) is None:
            return None
        approval_row = (
            self.store.connection()
            .execute("SELECT payload FROM approvals WHERE id = ?", (approval_id,))
            .fetchone()
        )
        if approval_row is None:
            return None
        try:
            approval_payload = json.loads(approval_row["payload"] or "{}")
        except (TypeError, ValueError):
            approval_payload = {}
        if not isinstance(approval_payload, dict) or not approval_payload.get("action_digest"):
            return None
        proposed_now = self._proposed_action(control, name, args, preview, approval_kind)
        if not verify_approval_digest(approval_payload, proposed_now):
            result = ToolResult(
                False,
                error="digest_mismatch: This action changed since approval was requested.",
            )
            self._publish_tool(control, name, args, result, preview)
            return result
        return None

    def _no_such_tool(self, args: dict[str, Any]) -> str:
        """Why a connected tool cannot be called, before the owner is asked about a name somebody made up."""
        tool = str(args.get("tool") or "").strip()
        knows = getattr(self.mcp, "knows", None)
        if self.mcp is not None and (not callable(knows) or knows(tool)):
            return ""
        hint = (
            " fs_read returns the text of a Word, Excel, PDF, notebook or SQLite file; use that."
            if re.search(r"pdf|excel|xlsx?|docx?|word|notebook|ipynb|sqlite", tool, re.I) else ""
        )
        near = connectors_mod.find_tools(tool)[:3]
        if near:
            hint += f" The nearest: {'; '.join(near)}."
        return f"there is no connected tool called {tool[:80]!r}.{hint}"

    @staticmethod
    def _note_source(control: _Control, name: str, target: str, result: ToolResult) -> None:
        if not result.ok:
            return
        if name in ("fs_write", "fs_patch", "fs_edit", "fs_multi_edit"):
            path = str(result.data.get("path") or target)
            if path not in control.pages:
                control.pages.append(path)
            return
        path = str(result.data.get("path") or "")
        # What it wrote itself, read back or printed by a command, is not a source.
        if name not in invented_mod.READS or path in control.pages or (control.pages and name in ("shell_run", "fs_search", "git_diff")):
            return
        if control.sources_chars < invented_mod.MAX_SEEN:
            control.sources.append(str(result.output or ""))
            control.sources_chars += len(control.sources[-1])

    @staticmethod
    def _claims_unchanged(control: _Control, text: str) -> bool:
        """It says it changed files, and nothing that changes files has run (a helper may have: that counts)."""
        if control.request.mode != "build" or not claims_mod.claimed_changes(text):
            return False
        changers = {*pace_mod.WRITE_TOOLS, "delegate", "shell_run", "proc_start", "put_for_review", "site_create"}
        return not any(ok and (tool in changers or failure_mod._is_write_tool(tool)) for tool, _target, ok in control.activity)

    @staticmethod
    def _unlooked(control: _Control) -> list[str]:
        """HTML files a build run wrote and never called page_look on (a call that failed still counts as looking)."""
        if control.request.mode != "build" or any(tool == "page_look" for tool, _target, _ok in control.activity):
            return []
        wrote = [t for tool, t, ok in control.activity if ok and tool in pace_mod.WRITE_TOOLS and t]
        return list(dict.fromkeys(t for t in wrote if t.lower().endswith((".html", ".htm"))))

    @staticmethod
    def _unused(control: _Control) -> list[str]:
        """New files only their tests load, in a run that also changed other code."""
        wrote = [(tool, target) for tool, target, ok in control.activity if ok and target]
        created = [target for tool, target in wrote if tool == "fs_write"]
        changed = [target for tool, target in wrote if tool in pace_mod.WRITE_TOOLS and tool != "fs_write"]
        if not created or not changed:
            return []
        try:
            return unused_mod.tested_only(Path(control.workspace), created, changed)
        except (OSError, ValueError, RecursionError):
            return []

    @staticmethod
    def _made_up(control: _Control) -> str:
        """A line for the report naming details on a written page that came from nowhere."""
        if not control.pages:
            return ""
        said = [
            str(item.get("content") or "")
            for item in control.record.get("transcript") or []
            if isinstance(item, dict) and item.get("role") == "user"
        ]
        known = "\n".join([control.request.prompt, *said, *control.sources])
        found = invented_mod.details(control.pages, Path(control.workspace), known)
        return invented_mod.warning(found) if found else ""

    @staticmethod
    def _where_it_is(control: _Control) -> str:
        """A line for the report: the work is in the conversation's own copy, not the owner's folder."""
        try:
            waiting = convtree.offer(control.project, control.session_id)
        except convtree.Unavailable as exc:
            return f"\n\nThis conversation's own copy of the project ({control.workspace}) cannot be read: {exc}."
        if not waiting.files:
            return ""
        count = len(waiting.files)
        return (
            f"\n\n{count} changed file{'s are' if count != 1 else ' is'} in this conversation's own copy and not in "
            f"your project folder yet: `{waiting.tree.path.relative_to(waiting.tree.repo)}`, on branch `{waiting.tree.branch}`."
        )

    def _set_status(self, run_id: str, status: str) -> None:
        now = _now()
        with self.store.transaction() as connection:
            connection.execute(
                "UPDATE runs SET status = ?, updated_at = ?, heartbeat_at = ? WHERE id = ?",
                (status, now, now, run_id),
            )

    def _set_approval(self, approval_id: str, status: str) -> None:
        with self.store.transaction() as connection:
            connection.execute(
                "UPDATE approvals SET status = ? WHERE id = ?", (status, approval_id)
            )

    def paused_s(self, run_id: str) -> float:
        """How long this run has waited for the owner so far; a caller's own time limit leaves it out."""
        with self._lock:
            control = self._controls.get(run_id)
        return float(control.paused_s) if control is not None else 0.0


def _summarise_dropped(dropped: list[dict[str, Any]]) -> str:
    """A short extractive summary of turns that fell out of a resumed session ('' when none did).

    No model call, so it is deterministic: the original request, as many recent requests as fit,
    and how the last dropped reply ended. Always within HISTORY_SUMMARY_CHARS.
    """
    requests: list[str] = []
    last_reply = ""
    for message in dropped:
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        if message.get("role") == "user":
            requests.append(content)
        elif message.get("role") == "assistant":
            last_reply = strip_reasoning(content)
    if not requests and not last_reply:
        return ""
    head = "[Summary of earlier turns in this session, shortened]"
    first = f"You first asked: {requests[0][:160]}" if requests else ""
    ending = f"It ended with: {last_reply[:200]}" if last_reply else ""
    middle = requests[1:]
    room = HISTORY_SUMMARY_CHARS - len("\n".join(x for x in (head, first, ending) if x)) - 60  # 60 for the omitted-count line
    taken: list[str] = []
    for request in reversed(middle):
        line = f"You asked: {request[:160]}"
        if len(line) + 1 > room:
            break
        taken.append(line)
        room -= len(line) + 1
    taken.reverse()
    omitted = len(middle) - len(taken)
    lines = [head]
    if first:
        lines.append(first)
    if omitted:
        lines.append(f"({omitted} earlier request{'s' if omitted != 1 else ''} not listed)")
    lines.extend(taken)
    if ending:
        lines.append(ending)
    return "\n".join(lines)[:HISTORY_SUMMARY_CHARS]
