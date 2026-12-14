"""The workbench model boundary.

The runtime never calls Ollama directly. It receives one object with a single
``chat`` method; the real adapter streams from the configured local endpoint,
and tests inject a scripted implementation. A missing host or model is a named
configuration error, not a process crash.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .. import config as config_mod
from . import interrupt
from .reasoning import ReasoningStreamFilter, strip_reasoning

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT_S = 120.0
# One call's wall-clock cap. The socket timeout only fires on silence, so a model
# that streams reasoning tokens for ten minutes never trips it (measured
# 2026-11-26: a read-only review run sat in one call until it was cancelled).
DEFAULT_CALL_S = 300.0


def _call_deadline(cfg: dict[str, Any]) -> float:
    section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
    try:
        seconds = float(section.get("model_call_s") or DEFAULT_CALL_S)
    except (TypeError, ValueError):
        seconds = DEFAULT_CALL_S
    return time.monotonic() + max(5.0, seconds)


def _check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise ModelError(
            "the model call ran past its wall-clock cap (workbench.runtime.model_call_s); "
            "it was still generating without finishing a reply"
        )


def resolve_api_key(cfg: dict[str, Any], env_name: str) -> str:
    """Resolve an API key from process env first, then the machine-local secrets file."""
    name = str(env_name or "").strip()
    if not name:
        return ""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    from .. import offload as offload_mod

    return str(offload_mod.read_secrets(cfg).get(name) or "").strip()


class ModelError(RuntimeError):
    """The model is unconfigured, unreachable, or returned an invalid stream."""


class ModelUnavailable(ModelError):
    """The endpoint could not be reached at all (refused, timed out, DNS).

    Only this falls through to a fallback provider: an error the provider
    returned (bad request, missing model, out of memory) says something about
    the request, and must not silently send the same context elsewhere.
    """


def _transport_error(exc: BaseException, what: str) -> ModelError:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            detail = exc.read(2000).decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            detail = ""
        message = f"{what} returned HTTP {exc.code}: {detail or exc.reason}"
        plain = {
            401: f"{what} refused the key (HTTP 401)",
            403: f"{what} refused the key (HTTP 403)",
            429: f"{what} has reached its limit for now (HTTP 429)",
        }
        if exc.code in plain:
            # The service's own words follow, shortened: they can be a page of JSON.
            message = f"{plain[exc.code]}: {' '.join(detail.split())[:200] or exc.reason}"
        # The status line arrives before any text streams, so a quota (429) or a gateway
        # error (502-504) is safe to hand to the next model; any other client error is about
        # the request itself and must not be replayed elsewhere.
        if exc.code in (429, 502, 503, 504):
            return ModelUnavailable(message)
        return ModelError(message)
    return ModelUnavailable(f"{what} is unreachable: {exc}")


class ModelCancelled(ModelError):
    """The owner cancelled the run while the model was working."""


@dataclass(frozen=True)
class ModelReply:
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    # True when the server stopped because the context was full (`done_reason`
    # is "length"), not because the model finished. An empty reply with this set
    # is a lack of room, not a model that had nothing to say.
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "tool_calls": self.tool_calls, "usage": self.usage}


class FakeModel:
    """A deterministic model used by the runtime tests and local demos."""

    def __init__(self, responses: list[ModelReply] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_delta: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> ModelReply:
        self.calls.append({"messages": messages, "tools": tools})
        if should_cancel is not None and should_cancel():
            raise ModelCancelled("run cancelled before the model reply")
        if not self.responses:
            raise ModelError("fake model has no scripted reply left")
        reply = self.responses.pop(0)
        if reply.text and on_delta is not None:
            on_delta(reply.text)
        return reply


def sanitize_tool_call_id(value: Any, fallback: str = "") -> str:
    """Return a provider/tool-call id containing only the supported characters."""
    raw = str(value or "").strip()
    sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", raw)
    if not sanitized:
        sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", str(fallback)).strip("_")
    return sanitized or "call"


def _ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy messages with Ollama's object-form tool arguments.

    The runtime keeps the canonical OpenAI shape (JSON-string arguments).
    Ollama validates the same field as an object and returns HTTP 400 for a
    string, so the conversion belongs in this adapter.
    """
    normalized: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, dict) and message.get("images"):
            # Ollama wants bare base64 strings, not {mime, b64} objects.
            message = {**message, "images": [i["b64"] for i in message["images"]]}
        if isinstance(message, dict):
            message = {
                k: v
                for k, v in message.items()
                if k not in ("thinking", "reasoning_content")
            }
            if message.get("role") == "assistant" and isinstance(message.get("content"), str):
                message = {**message, "content": strip_reasoning(str(message["content"]))}
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        if not isinstance(calls, list):
            normalized.append(message)
            continue
        converted: list[Any] = []
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict):
                converted.append(call)
                continue
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            bare = {k: v for k, v in call.items() if k != "extra_content"}
            converted.append({**bare, "function": {**function, "arguments": arguments}})
        normalized.append({**message, "tool_calls": converted})
    return normalized


def _tool_calls(raw: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return calls
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        function = (
            entry.get("function") if isinstance(entry.get("function"), dict) else entry
        )
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        arguments = function.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        call: dict[str, Any] = {"name": name, "arguments": arguments}
        # Opaque to Faraday. Gemini refuses the next step unless it comes back.
        if isinstance(entry.get("extra_content"), dict):
            call["extra_content"] = entry["extra_content"]
        calls.append(call)
    return calls


# A reply with no text, no call and at least this many tokens generated was a tool call
# the server could not parse (about 60 in every measured case); a bare stop is one or two.
LOST_CALL_TOKENS = 8


def _trailing_repeat_len(
    buf: str,
    *,
    repeats: int = 4,
    min_unit: int = 24,
    max_unit: int = 220,
) -> int:
    """Return redundant char count when *buf* ends with *repeats* identical prose chunks."""
    n = len(buf)
    limit = min(max_unit, n // repeats)
    for unit_len in range(min_unit, limit + 1):
        unit = buf[n - unit_len : n]
        if any(ch.isalnum() for ch in unit) and len(set(unit)) >= 6 and buf.endswith(unit * repeats):
            return unit_len * (repeats - 1)
    return 0


def _nested_list(tool: dict[str, Any]) -> bool:
    """Whether a tool takes a list of objects, the shape small models close wrongly."""
    properties = ((tool.get("function") or {}).get("parameters") or {}).get("properties") or {}
    return any(
        isinstance(spec, dict) and spec.get("type") == "array" and (spec.get("items") or {}).get("type") == "object"
        for spec in properties.values()
    )


def _retry_lost_tool_call(
    chat_once: Callable[..., tuple[ModelReply, bool]],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    on_delta: Callable[[str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ModelReply:
    """Run one turn and retry once without nested-object tools if the server dropped a call."""
    reply, lost = chat_once(messages, tools, on_delta=on_delta, should_cancel=should_cancel)
    simpler = [tool for tool in tools if not _nested_list(tool)] if lost else []
    if not simpler or len(simpler) == len(tools):
        return reply
    said = "Your last tool call was malformed and was not run. Carry on with the next step using only the tools you have"
    if any((tool.get("function") or {}).get("name") == "fs_patch" for tool in simpler):
        said += ": fs_patch for one change to one file"
    told = [*messages, {"role": "user", "content": said + "."}]
    again, _lost = chat_once(told, simpler, on_delta=on_delta, should_cancel=should_cancel)
    usage = {key: reply.usage.get(key, 0) + again.usage.get(key, 0) for key in ("prompt", "completion")}
    if "cached" in reply.usage or "cached" in again.usage:
        usage["cached"] = reply.usage.get("cached", 0) + again.usage.get("cached", 0)
    return ModelReply(again.text, again.tool_calls, usage, again.truncated)


class OllamaModel:
    """Streaming ``/api/chat`` adapter for the configured local Ollama host."""

    def __init__(
        self,
        cfg: dict[str, Any],
        agent: str = "builder",
        *,
        host: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self.cfg = cfg
        self.agent = agent
        self.host = str(
            host
            or config_mod.get(cfg, "models", "local_ollama_host", default=DEFAULT_HOST)
            or DEFAULT_HOST
        ).rstrip("/")
        self.model = str(
            model
            or config_mod.get(cfg, "workbench", "runtime", "model", default="")
            or config_mod.get(cfg, "models", "roster", agent, "model", default="")
            or ""
        ).strip()
        configured_timeout = config_mod.get(
            cfg, "workbench", "runtime", "model_timeout_s", default=None
        )
        self.timeout_s = max(
            1.0, float(timeout_s or configured_timeout or DEFAULT_TIMEOUT_S)
        )
        if not self.host.startswith(("http://", "https://")):
            raise ModelError("models.local_ollama_host must be an http(s) URL")
        if not self.model or self.model.lower() == "none":
            raise ModelError(f"no model is configured for agent {agent!r}")

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_delta: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> ModelReply:
        tools = [tool for tool in tools if not self._unwritable(tool)]
        return _retry_lost_tool_call(
            self._chat_once, messages, tools, on_delta=on_delta, should_cancel=should_cancel
        )

    def _unwritable(self, tool: dict[str, Any]) -> bool:
        """gemma closes fs_multi_edit's nested list wrongly and the call is lost; fs_patch does the same work."""
        return self.model.startswith("gemma") and (tool.get("function") or {}).get("name") == "fs_multi_edit"

    def _chat_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_delta: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> tuple[ModelReply, bool]:
        if should_cancel is not None and should_cancel():
            raise ModelCancelled("run cancelled before the model request")
        from .. import gpu as gpu_mod

        gpu_mod.prepare_provider_vram(self.cfg, "ollama")
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": True,
            "messages": _ollama_messages(messages),
            "options": {
                "temperature": float(
                    config_mod.get(
                        self.cfg,
                        "models",
                        "roster",
                        self.agent,
                        "temperature",
                        default=0.1,
                    )
                ),
                "num_ctx": int(
                    config_mod.get(
                        self.cfg,
                        "models",
                        "roster",
                        self.agent,
                        "context_tokens",
                        default=16384,
                    )
                ),
            },
        }
        # The roster's `think` is a measured setting (a recorded decision: with the analysis
        # channel on, qwen3.6 spends the whole budget before writing a token). The
        # workbench never sent it, so its agent ran with the model's default.
        think = config_mod.get(self.cfg, "workbench", "runtime", "think", default=None)
        if think is None:
            think = config_mod.get(self.cfg, "models", "roster", self.agent, "think", default=None)
        if isinstance(think, bool):
            payload["think"] = think
        if tools:
            payload["tools"] = tools
        request = urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        text: list[str] = []
        truncated = False
        thought = False
        calls: list[dict[str, Any]] = []
        usage: dict[str, int] = {}
        reasoning = ReasoningStreamFilter()
        deadline = _call_deadline(self.cfg)
        try:
            with interrupt.opened(request, self.timeout_s, should_cancel) as (response, _held):
                for raw in response:
                    if should_cancel is not None and should_cancel():
                        raise ModelCancelled(
                            "run cancelled while the model was streaming"
                        )
                    _check_deadline(deadline)
                    if not raw.strip():
                        continue
                    try:
                        packet = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ModelError(
                            f"Ollama returned a malformed stream: {exc}"
                        ) from exc
                    if packet.get("error"):
                        raise ModelError(f"Ollama error: {packet['error']}")
                    message = (
                        packet.get("message")
                        if isinstance(packet.get("message"), dict)
                        else {}
                    )
                    thought = thought or bool(message.get("thinking"))
                    chunk = str(message.get("content") or "")
                    if chunk:
                        text.append(chunk)
                        if on_delta is not None:
                            visible = reasoning.feed(chunk)
                            if visible:
                                on_delta(visible)
                    calls.extend(_tool_calls(message.get("tool_calls")))
                    usage = {
                        "prompt": int(
                            packet.get("prompt_eval_count") or usage.get("prompt", 0)
                        ),
                        "completion": int(
                            packet.get("eval_count") or usage.get("completion", 0)
                        ),
                    }
                    if packet.get("done"):
                        truncated = packet.get("done_reason") == "length"
                        break
        except ModelCancelled:
            raise
        except interrupt.HungUp as exc:
            raise ModelCancelled("run cancelled while the model was working") from exc
        except (OSError, urllib.error.URLError) as exc:
            raise _transport_error(exc, "the local model") from exc
        except ValueError as exc:
            raise ModelError(f"the local model returned an invalid response: {exc}") from exc
        if on_delta is not None:
            tail = reasoning.flush()
            if tail:
                on_delta(tail)
        lost = not (text or calls or truncated or thought) and usage.get("completion", 0) >= LOST_CALL_TOKENS
        return ModelReply(strip_reasoning("".join(text)), calls, usage, truncated), lost


GOOGLE_HOST = "generativelanguage.googleapis.com"
# Google's documented stand-in for a call that another model made.
NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _is_google(base_url: str) -> bool:
    return urllib.parse.urlsplit(str(base_url)).hostname == GOOGLE_HOST


def _signed(calls: list[Any], google: bool) -> list[Any]:
    """Tool calls with Gemini's signature for Gemini, and without it for anyone else."""
    out: list[Any] = []
    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            out.append(call)
            continue
        item = {k: v for k, v in call.items() if k != "extra_content"}
        if google and call.get("extra_content"):
            item["extra_content"] = call["extra_content"]
        elif google and index == 0:
            item["extra_content"] = NO_SIGNATURE
        out.append(item)
    return out


def _openai_messages(messages: list[dict[str, Any]], *, google: bool = False) -> list[dict[str, Any]]:
    """The runtime's canonical shape is already OpenAI's; keep only its keys."""
    allowed = {"role", "content", "tool_calls", "tool_call_id", "name"}
    out: list[dict[str, Any]] = []
    for message in messages:
        item = {k: v for k, v in message.items() if k in allowed}
        if item.get("content") is None:
            item["content"] = ""
        if item.get("role") == "assistant" and isinstance(item.get("content"), str):
            item["content"] = strip_reasoning(str(item["content"]))
        if isinstance(item.get("tool_calls"), list):
            item["tool_calls"] = _signed(item["tool_calls"], google)
        if message.get("images"):
            item["content"] = [{"type": "text", "text": str(item["content"])}] + [
                {"type": "image_url", "image_url": {"url": f"data:{i['mime']};base64,{i['b64']}"}}
                for i in message["images"]
            ]
        out.append(item)
    return out


class OpenAICompatModel:
    """Streaming ``/chat/completions`` adapter for any OpenAI-compatible server.

    llama.cpp's server, vLLM, LM Studio, OpenRouter and most hosted providers
    speak this protocol, so one adapter reaches all of them with native tool
    calls. Tool-call arguments arrive as string fragments keyed by index and are
    assembled before parsing. The key is read from an environment variable,
    never from the config file.
    """

    def __init__(
        self,
        cfg: dict[str, Any],
        agent: str = "builder",
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key_env: str | None = None,
        timeout_s: float | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        think: bool | None = None,
        free_tier: bool | None = None,
        ledger: Any = None,
    ) -> None:
        self.cfg = cfg
        self.agent = agent
        # Set for a hosted provider: the call is checked against the spend cap first
        # and recorded after, the same as the Anthropic adapter.
        self.ledger = ledger
        section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        self.base_url = str(base_url or section.get("base_url") or "").rstrip("/")
        self.model = str(
            model
            or section.get("model")
            or config_mod.get(cfg, "models", "roster", agent, "model", default="")
            or ""
        ).strip()
        self.api_key_env = str(api_key_env or section.get("api_key_env") or "").strip()
        self.timeout_s = max(
            1.0, float(timeout_s or section.get("model_timeout_s") or DEFAULT_TIMEOUT_S)
        )
        self.temperature = float(
            temperature
            if temperature is not None
            else config_mod.get(cfg, "models", "roster", agent, "temperature", default=0.1)
        )
        raw_max_tokens = (
            max_tokens
            if max_tokens is not None
            else section.get("max_tokens")
        )
        self.max_tokens = int(raw_max_tokens) if raw_max_tokens is not None else None
        raw_think = think if think is not None else section.get("think")
        if raw_think is None:
            raw_think = config_mod.get(cfg, "models", "roster", agent, "think", default=None)
        self.think: bool | None = bool(raw_think) if isinstance(raw_think, bool) else None
        self.free_tier = bool(section.get("free_tier") if free_tier is None else free_tier)
        if not self.base_url.startswith(("http://", "https://")):
            raise ModelError("workbench.runtime.base_url must be an http(s) URL")
        if not self.model:
            raise ModelError(f"no model is configured for agent {agent!r}")
        if ledger is None and _is_hosted({"provider": "openai", "base_url": self.base_url}) and not self.free_tier:
            raise ModelError("hosted models need a spend ledger")

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_delta: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> ModelReply:
        return _retry_lost_tool_call(
            self._chat_once, messages, tools, on_delta=on_delta, should_cancel=should_cancel
        )

    def _chat_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_delta: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> tuple[ModelReply, bool]:
        if should_cancel is not None and should_cancel():
            raise ModelCancelled("run cancelled before the model request")
        if self.ledger is not None:
            from .spend import SpendRefused

            try:
                self.ledger.check(self.model)
            except SpendRefused as exc:
                raise ModelError(str(exc)) from exc
        is_local = self.ledger is None and not _is_hosted({"provider": "openai", "base_url": self.base_url})
        if is_local:
            from .. import gpu as gpu_mod

            root = gpu_mod.llama_swap_root(self.cfg)
            if root and self.base_url.startswith(root):
                gpu_mod.prepare_provider_vram(self.cfg, "llama_cpp")
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": self.temperature,
            "messages": _openai_messages(messages, google=_is_google(self.base_url)),
        }
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if is_local:
            payload["repeat_penalty"] = 1.1
            payload["presence_penalty"] = 0.4
            if self.think is False:
                payload["chat_template_kwargs"] = {"enable_thinking": False}
                payload["reasoning_effort"] = "none"
            elif self.think is True:
                payload["chat_template_kwargs"] = {"enable_thinking": True}
        if tools:
            payload["tools"] = tools
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        key = resolve_api_key(self.cfg, self.api_key_env) if self.api_key_env else ""
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        text: list[str] = []
        joined_len = 0
        repeat_trim = 0
        truncated = False
        thought = False
        fragments: list[dict[str, Any]] = []
        usage: dict[str, int] = {}
        reasoning = ReasoningStreamFilter()
        try:
            deadline = _call_deadline(self.cfg)
            with interrupt.opened(request, self.timeout_s, should_cancel) as (response, _held):
                for raw in response:
                    if should_cancel is not None and should_cancel():
                        raise ModelCancelled("run cancelled while the model was streaming")
                    _check_deadline(deadline)
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        packet = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise ModelError(f"the provider returned a malformed stream: {exc}") from exc
                    if isinstance(packet.get("error"), dict | str):
                        raise ModelError(f"provider error: {packet['error']}")
                    if isinstance(packet.get("usage"), dict):
                        raw_usage = packet["usage"]
                        usage = {
                            "prompt": int(raw_usage.get("prompt_tokens") or 0),
                            "completion": int(raw_usage.get("completion_tokens") or 0),
                        }
                        details = raw_usage.get("prompt_tokens_details")
                        if isinstance(details, dict) and details.get("cached_tokens") is not None:
                            usage["cached"] = int(details.get("cached_tokens") or 0)
                    timings = packet.get("timings")
                    if isinstance(timings, dict) and timings.get("cache_n") is not None:
                        usage["cached"] = int(timings.get("cache_n") or 0)
                    for choice in packet.get("choices") or []:
                        if choice.get("finish_reason") == "length":
                            truncated = True
                        delta = choice.get("delta") or {}
                        if delta.get("reasoning_content"):
                            thought = True
                        chunk = delta.get("content")
                        if isinstance(chunk, str) and chunk:
                            text.append(chunk)
                            joined_len += len(chunk)
                            if on_delta is not None:
                                visible = reasoning.feed(chunk)
                                if visible:
                                    on_delta(visible)
                            if is_local and joined_len >= 96 and not fragments:
                                repeat_trim = _trailing_repeat_len("".join(text)[-960:])
                                if repeat_trim > 0:
                                    truncated = True
                                    break
                        fragments.extend(delta.get("tool_calls") or [])
                    if repeat_trim > 0:
                        break
        except ModelCancelled:
            raise
        except interrupt.HungUp as exc:
            raise ModelCancelled("run cancelled while the model was working") from exc
        except (OSError, urllib.error.URLError) as exc:
            raise _transport_error(exc, "the model endpoint") from exc
        except ValueError as exc:
            raise ModelError(f"the model endpoint returned an invalid response: {exc}") from exc
        if on_delta is not None:
            tail = reasoning.flush()
            if tail:
                on_delta(tail)
        if self.ledger is not None:
            if not usage.get("prompt") and not usage.get("completion"):
                # Some hosts send no usage. Charge a rough estimate (about 3 characters a
                # token) rather than nothing, so the cap still holds.
                usage = {
                    "prompt": len(json.dumps(payload["messages"])) // 3,
                    "completion": sum(len(piece) for piece in text) // 3,
                }
            self.ledger.record(self.model, usage)
        calls = _assemble_tool_calls(fragments)
        full_text = "".join(text)
        if repeat_trim > 0 and repeat_trim < len(full_text):
            full_text = full_text[:-repeat_trim].rstrip()
        lost = (
            (is_local and not (full_text or calls or truncated or thought) and usage.get("completion", 0) >= LOST_CALL_TOKENS)
            or (repeat_trim > 0 and not calls)
        )
        return ModelReply(strip_reasoning(full_text), calls, usage, truncated), lost


def _assemble_tool_calls(fragments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join streamed tool-call deltas by index.

    Arguments arrive in pieces and are concatenated. A name is sent once by
    OpenAI, but some servers repeat it in every delta, so it is assigned, never
    appended.
    """
    partial: dict[int, dict[str, Any]] = {}
    for fragment in fragments:
        function = fragment.get("function") or {}
        index = fragment.get("index")
        if index is None:
            # Some servers send whole calls without an index: a new id is a new call.
            same = [n for n, slot in partial.items() if fragment.get("id") and slot["id"] == fragment["id"]]
            fresh = bool(function.get("name")) or not partial
            index = same[0] if same else (max(partial, default=-1) + 1 if fresh else max(partial))
        slot = partial.setdefault(int(index), {"id": "", "name": "", "arguments": ""})
        if fragment.get("id"):
            slot["id"] = fragment["id"]
        if function.get("name"):
            slot["name"] = str(function["name"])
        if function.get("arguments"):
            slot["arguments"] += str(function["arguments"])
        if isinstance(fragment.get("extra_content"), dict):
            slot["extra_content"] = fragment["extra_content"]
    return _tool_calls(
        [
            {
                "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"},
                "extra_content": slot.get("extra_content"),
            }
            for _, slot in sorted(partial.items())
        ]
    )


class FallbackModel:
    """Try each model in order until one answers.

    Only an unreachable or failing provider falls through; a reply that already
    streamed text to the owner is never retried elsewhere, because the second
    answer would be appended to the first on screen.
    """

    def __init__(self, models: list[Any]) -> None:
        if not models:
            raise ModelError("no model is configured")
        self.models = models
        # Set by the runtime: told each time a later provider takes over.
        self.on_fallback: Callable[[dict[str, Any]], None] | None = None
        # The model whose reply the last call returned.
        self.answered_by = ""

    def chat(self, messages, tools, *, on_delta=None, should_cancel=None) -> ModelReply:
        errors: list[str] = []
        self.answered_by = ""
        for model in self.models:
            streamed = False

            def relay(chunk: str) -> None:
                nonlocal streamed
                streamed = True
                if on_delta is not None:
                    on_delta(chunk)

            if errors and self.on_fallback is not None:
                self.on_fallback(
                    {
                        "from": getattr(self.models[len(errors) - 1], "model", "?"),
                        "to": getattr(model, "model", "?"),
                        "reason": errors[-1],
                    }
                )
            name = getattr(model, "model", "?")
            try:
                reply = model.chat(messages, tools, on_delta=relay, should_cancel=should_cancel)
            except ModelCancelled:
                raise
            except ModelUnavailable as exc:
                if streamed:
                    raise
                errors.append(f"{name}: {exc}")
                continue
            except ModelError as exc:
                if not errors or type(exc) is not ModelError:
                    raise
                # A later model refused the request itself (a bad key, say). It still ends the
                # chain, but the owner needs every earlier reason too, not only the last one.
                errors.append(f"{name}: {exc}")
                failed = ModelError("every provider failed: " + "; ".join(errors))
                failed.attempts = list(errors)
                raise failed from exc
            self.answered_by = str(name)
            return reply
        failed = ModelUnavailable("every provider failed: " + "; ".join(errors))
        failed.attempts = list(errors)
        raise failed


PROVIDERS = {
    "ollama": OllamaModel,
    "openai": OpenAICompatModel,
    "llama_cpp": OpenAICompatModel,
    "anthropic": None,
}


def effective_spec(cfg: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """`spec` with the host an Ollama or llama_cpp model will really use filled in.

    A spec with no `host` talks to `models.local_ollama_host`, which may be another machine.
    """
    out = dict(spec)
    provider = str(out.get("provider") or "ollama").strip().lower()
    if provider == "ollama" and not out.get("host"):
        host = config_mod.get(cfg, "models", "local_ollama_host", default="")
        if host:
            out["host"] = host
    elif provider == "llama_cpp" and not out.get("base_url"):
        base_url = config_mod.get(
            cfg, "models", "local_llama_host", default="http://127.0.0.1:8080/v1"
        )
        if base_url:
            out["base_url"] = base_url
    return out


def _is_hosted(spec: dict[str, Any], section: dict[str, Any] | None = None) -> bool:
    """Does this provider send the prompt off the machine (and cost money)?

    An OpenAI-compatible provider with no URL of its own uses the runtime section's, so
    that URL decides.
    """
    provider = str(spec.get("provider") or "ollama").strip().lower()
    if provider == "anthropic":
        return True
    if provider == "ollama":
        # A remote Ollama server is a different machine, even though it costs nothing.
        host = urllib.parse.urlparse(str(spec.get("host") or "")).hostname or ""
        return host not in ("", "localhost", "127.0.0.1", "::1")
    if provider in ("openai", "llama_cpp"):
        url = spec.get("base_url") or (section or {}).get("base_url") or ""
        host = urllib.parse.urlparse(str(url)).hostname or ""
        return host not in ("", "localhost", "127.0.0.1", "::1")
    return False


def _one(cfg: dict[str, Any], agent: str, spec: dict[str, Any]) -> Any:
    provider = str(spec.get("provider") or "ollama").strip().lower()
    if provider == "anthropic":
        from .anthropic_model import AnthropicModel
        from .spend import SpendLedger

        return AnthropicModel(
            cfg,
            agent,
            base_url=spec.get("base_url"),
            model=spec.get("model"),
            api_key_env=spec.get("api_key_env"),
            timeout_s=spec.get("model_timeout_s"),
            ledger=SpendLedger(cfg),
        )
    factory = PROVIDERS.get(provider)
    if factory is None:
        raise ModelError(f"unknown provider {provider!r}; one of {', '.join(PROVIDERS)}")
    if factory is OpenAICompatModel:
        from .spend import SpendLedger

        runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        resolved_spec = effective_spec(cfg, spec)
        is_hosted = _is_hosted(resolved_spec, runtime_section)
        free_tier = bool(resolved_spec.get("free_tier"))
        return OpenAICompatModel(
            cfg,
            agent,
            base_url=resolved_spec.get("base_url"),
            model=resolved_spec.get("model"),
            api_key_env=resolved_spec.get("api_key_env"),
            timeout_s=resolved_spec.get("model_timeout_s"),
            temperature=resolved_spec.get("temperature"),
            max_tokens=resolved_spec.get("max_tokens"),
            think=resolved_spec.get("think"),
            free_tier=free_tier,
            ledger=SpendLedger(cfg) if (is_hosted and not free_tier) else None,
        )
    return OllamaModel(
        cfg, agent, host=spec.get("host"), model=spec.get("model"), timeout_s=spec.get("model_timeout_s")
    )


def build_model(cfg: dict[str, Any], agent: str = "builder") -> Any:
    """The configured provider, wrapped with its fallbacks when there are any."""
    section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
    primary = _one(cfg, agent, section)
    fallbacks = section.get("fallbacks") if isinstance(section.get("fallbacks"), list) else []
    chain = [primary]
    skipped: list[str] = []
    for spec in fallbacks:
        if not isinstance(spec, dict):
            skipped.append(f"{spec!r}: not a mapping")
            continue
        merged = {"model_timeout_s": section.get("model_timeout_s"), **spec}
        resolved = effective_spec(cfg, merged)
        if _is_hosted(resolved, section) and not section.get("allow_hosted"):
            skipped.append(f"{spec.get('provider') or '?'}: hosted fallback needs workbench.runtime.allow_hosted: true")
            continue
        try:
            chain.append(_one(cfg, agent, resolved))
        except ModelError as exc:
            # A typo in a fallback must not take down a working primary.
            skipped.append(f"{spec.get('provider') or '?'}: {exc}")
    if len(chain) == 1:
        primary.skipped_fallbacks = skipped
        return primary
    wrapped = FallbackModel(chain)
    wrapped.skipped_fallbacks = skipped
    wrapped.model = getattr(primary, "model", "")
    return wrapped
