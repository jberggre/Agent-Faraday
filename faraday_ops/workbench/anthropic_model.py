"""Streaming Anthropic Messages adapter with prompt caching and a spend cap.

The runtime's canonical messages are OpenAI-shaped; this module translates them
to Anthropic content blocks and back, marks the stable prompt prefix for
caching, and routes every call through a `SpendLedger`. The key is read from the
environment variable named in config and never appears in an error or event.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .. import config as config_mod
from .model import ModelCancelled, ModelError, ModelReply, _call_deadline, _check_deadline, _transport_error
from .spend import SpendLedger, SpendRefused

DEFAULT_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
MAX_TOKENS = 8192
CACHE = {"type": "ephemeral"}


def tools_to_anthropic(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for tool in tools:
        fn = tool.get("function") or tool
        out.append(
            {
                "name": fn.get("name"),
                "description": fn.get("description") or "",
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return out


def to_anthropic(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(system blocks, messages) from the canonical OpenAI-shaped list."""
    system: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content") or ""
        if role == "system":
            if content:
                system.append({"type": "text", "text": str(content)})
        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            if content:
                blocks.append({"type": "text", "text": str(content)})
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args or "{}")
                    except json.JSONDecodeError:
                        args = {}
                blocks.append({"type": "tool_use", "id": call.get("id"), "name": fn.get("name"), "input": args})
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": message.get("tool_call_id"), "content": str(content)}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        else:
            parts: list[dict[str, Any]] = [
                {"type": "image", "source": {"type": "base64", "media_type": i["mime"], "data": i["b64"]}}
                for i in message.get("images") or []
            ]
            parts.append({"type": "text", "text": str(content)})
            out.append({"role": "user", "content": parts})
    return system, out


def with_cache(
    system: list[dict[str, Any]], tools: list[dict[str, Any]], messages: list[dict[str, Any]]
) -> None:
    """Mark at most three stable-prefix positions, in place."""
    if system:
        system[-1]["cache_control"] = CACHE
    if tools:
        tools[-1]["cache_control"] = CACHE
    # The last block of the last user message before the newest turn.
    users = [m for m in messages if m["role"] == "user"]
    if len(users) >= 2 and users[-2]["content"]:
        users[-2]["content"][-1]["cache_control"] = CACHE


class AnthropicModel:
    def __init__(
        self,
        cfg: dict[str, Any],
        agent: str = "builder",
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key_env: str | None = None,
        timeout_s: float | None = None,
        ledger: SpendLedger | None = None,
    ) -> None:
        self.cfg = cfg
        self.agent = agent
        self.base_url = (base_url or DEFAULT_URL).rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise ModelError("the Anthropic base_url must be an http(s) URL")
        self.model = str(model or config_mod.get(cfg, "models", "roster", agent, "model", default="") or "").strip()
        if not self.model:
            raise ModelError(f"no model is configured for agent {agent!r}")
        self.api_key_env = str(api_key_env or "ANTHROPIC_API_KEY").strip()
        self.timeout_s = max(1.0, float(timeout_s or 600.0))
        self.ledger = ledger

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_delta: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> ModelReply:
        if should_cancel is not None and should_cancel():
            raise ModelCancelled("run cancelled before the model request")
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise ModelError(f"the environment variable {self.api_key_env} is not set")
        if self.ledger is None:
            raise ModelError("hosted models need a spend ledger")
        try:
            self.ledger.check(self.model)
        except SpendRefused as exc:
            raise ModelError(str(exc)) from exc
        system, msgs = to_anthropic(messages)
        wire_tools = tools_to_anthropic(tools)
        with_cache(system, wire_tools, msgs)
        payload: dict[str, Any] = {"model": self.model, "max_tokens": MAX_TOKENS, "stream": True, "messages": msgs}
        if system:
            payload["system"] = system
        if wire_tools:
            payload["tools"] = wire_tools
        request = urllib.request.Request(
            self.base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "content-type": "application/json",
                "x-api-key": key,
                "anthropic-version": API_VERSION,
                "accept": "text/event-stream",
            },
            method="POST",
        )
        text: list[str] = []
        blocks: dict[int, dict[str, Any]] = {}
        usage = {"prompt": 0, "completion": 0, "cache_read": 0, "cache_write": 0}
        deadline = _call_deadline(self.cfg)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                for raw in response:
                    if should_cancel is not None and should_cancel():
                        raise ModelCancelled("run cancelled while the model was streaming")
                    _check_deadline(deadline)
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except json.JSONDecodeError as exc:
                        raise ModelError(f"the provider returned a malformed stream: {exc}") from exc
                    kind = event.get("type")
                    if kind == "message_start":
                        u = (event.get("message") or {}).get("usage") or {}
                        cr, cw = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
                        usage["cache_read"], usage["cache_write"] = cr, cw
                        usage["prompt"] = int(u.get("input_tokens") or 0) + cr + cw
                    elif kind == "content_block_start":
                        block = event.get("content_block") or {}
                        blocks[int(event.get("index") or 0)] = {"type": block.get("type"), "name": block.get("name"), "json": ""}
                    elif kind == "content_block_delta":
                        delta = event.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            text.append(delta["text"])
                            if on_delta is not None:
                                on_delta(delta["text"])
                        elif delta.get("type") == "input_json_delta":
                            blocks.setdefault(int(event.get("index") or 0), {"type": "tool_use", "name": "", "json": ""})["json"] += delta.get("partial_json") or ""
                    elif kind == "message_delta":
                        usage["completion"] = int((event.get("usage") or {}).get("output_tokens") or usage["completion"])
                    elif kind == "error":
                        raise ModelError(f"provider error: {(event.get('error') or {}).get('message') or event.get('error')}")
        except ModelCancelled:
            raise
        except urllib.error.HTTPError as exc:
            raise _transport_error(exc, "the Anthropic API") from exc
        except (OSError, urllib.error.URLError) as exc:
            raise _transport_error(exc, "the Anthropic API") from exc
        finally:
            pass
        calls = []
        for _, block in sorted(blocks.items()):
            if block.get("type") != "tool_use":
                continue
            try:
                arguments = json.loads(block["json"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            calls.append({"name": str(block.get("name") or ""), "arguments": arguments if isinstance(arguments, dict) else {}})
        self.ledger.record(self.model, usage)
        return ModelReply("".join(text), calls, usage)
