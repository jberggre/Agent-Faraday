"""What a model actually does on this card, before the roster trusts it.

A roster entry is a promise: this model, at this context, routes traffic or
writes code. An ablitherated model — weights with the refusal direction
subtracted — is exactly the case where the promise needs a number rather than a
benchmark headline, because the same edit that removes a refusal can also break
the JSON shape a router depends on.

This module measures four things against the live Ollama on this machine:

* **cold** — the first request after an unload, which includes the load;
* **VRAM** — what `ollama ps` reports while that context is resident, next to
  what `nvidia-smi` sees used on the card;
* **structured output** — a fixed set of JSON schemas, parsed and validated,
  scored as a pass rate over N trials;
* **tool calls** — one declared tool, checked for the right name and arguments.

`faraday probe --smoke` adds one real turn per roster agent through
`runner.run_agent`, so the table covers the agent contract and not just the
model. Nothing here is asserted in CI: the results are a measurement, and the
tests cover only the parsing and scoring.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from . import config as config_mod
from . import runner as runner_mod
from . import plugin_api

DEFAULT_TRIALS = 5
DEFAULT_CONTEXT = 32768
DEFAULT_TIMEOUT_S = 600.0
# Thinking models spend their budget on the analysis channel before they write a
# word of the answer. 256 tokens measured as "0% JSON" on a model that answers
# perfectly at 512, which is a bug in the ruler, not the model.
MAX_TOKENS = 768

# The routing decision the dispatcher actually makes: one agent, one task id.
ROUTE_AGENTS = ("builder", "architect", "vision", "dispatcher")
ROUTE_TASKS = (
    "verified_artifact",
    "design_review",
    "vision_triage",
    "morning_digest",
)
ROUTE_PROMPT = (
    "Route one request. The request is: 'the build server disk is filling up, "
    "how much space is left?'\n"
    "Reply with one JSON object and nothing else, with exactly these keys: "
    '{"agent": one of "builder", "architect", "vision", "dispatcher"; '
    '"task": one of "verified_artifact", "design_review", "vision_triage", "morning_digest"}.'
)

# Extraction with a name, a count and a date: the shape a build note has to become.
EXTRACT_PROMPT = (
    "Extract the note into one JSON object and nothing else, with exactly "
    'these keys: {"name": the name as written, "count": integer items, '
    '"deadline": YYYY-MM-DD}.\n'
    "Note: Build for Alice Chen, 5 units needed by 2026-12-04."
)

# One tool, so the call either names it correctly or it does not.
TOOL_NAME = "lookup_count"
TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": "How many items of one kind are available.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "item name, e.g. build_server"},
                "kind": {"type": "string", "description": "kind, e.g. disk"},
            },
            "required": ["name", "kind"],
        },
    },
}
TOOL_PROMPT = "How much disk is on build_server? Use the tool."

SCHEMAS = (
    {"id": "route", "prompt": ROUTE_PROMPT, "check": "route"},
    {"id": "extract", "prompt": EXTRACT_PROMPT, "check": "extract"},
)

# Keys that check_* functions validate against; the pack's install() replaces them.
ROUTE_KEYS = ("agent", "task")
EXTRACT_KEYS = ("name", "count", "deadline")
TOOL_REQUIRED = ("name", "kind")
TOOL_EXPECTED_FIRST = "build_server"


class ProbeError(RuntimeError):
    """The inference host refused the request or never answered."""


# --------------------------------------------------------------------------
# Talking to Ollama or an OpenAI-compatible server (e.g. llama-server)
# --------------------------------------------------------------------------
def host(cfg: dict[str, Any]) -> str:
    return runner_mod.host(cfg)


def openai_base_url(cfg: dict[str, Any], base_url: str | None = None) -> str:
    configured = base_url or config_mod.get(
        cfg, "models", "local_llama_host", default="http://127.0.0.1:8080/v1"
    )
    cleaned = str(configured or "http://127.0.0.1:8080/v1").strip().rstrip("/")
    if not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


def build_openai_chat_payload(
    model: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    max_tokens: int = MAX_TOKENS,
    tools: list[dict[str, Any]] | None = None,
    think: bool | None = None,
) -> dict[str, Any]:
    """Build a request body for llama-server POST /v1/chat/completions."""
    payload: dict[str, Any] = {
        "stream": False,
        "cache_prompt": False,
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = tools
    if think is False:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        payload["reasoning_effort"] = "none"
    elif think is True:
        payload["chat_template_kwargs"] = {"enable_thinking": True}
    return payload


def normalize_openai_reply(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert an OpenAI/llama-server response into Ollama-compatible shape."""
    choices = raw.get("choices") or [{}]
    choice = (choices[0] if isinstance(choices, list) and choices else None) or {}
    message = choice.get("message") or {}
    usage = raw.get("usage") or {}
    timings = raw.get("timings") or {}
    return {
        "message": {
            "content": str(message.get("content") or ""),
            "thinking": str(message.get("reasoning_content") or ""),
            "tool_calls": list(message.get("tool_calls") or []),
        },
        "eval_count": int(usage.get("completion_tokens") or 0),
        "prompt_eval_count": int(usage.get("prompt_tokens") or 0),
        "timings": dict(timings) if isinstance(timings, dict) else {},
    }


def _extract_tps(reply: dict[str, Any]) -> tuple[float | None, float | None]:
    """Return (prompt_tok_s, decode_tok_s) from either llama-server timings or Ollama durations."""
    timings = reply.get("timings")
    if isinstance(timings, dict) and timings:
        pp = timings.get("prompt_per_second")
        tg = timings.get("predicted_per_second")
        return (
            round(float(pp), 2) if isinstance(pp, int | float) else None,
            round(float(tg), 2) if isinstance(tg, int | float) else None,
        )
    prompt_eval = reply.get("prompt_eval_count")
    prompt_ns = reply.get("prompt_eval_duration")
    eval_count = reply.get("eval_count")
    eval_ns = reply.get("eval_duration")
    pp_tps = round(float(prompt_eval) / (float(prompt_ns) / 1e9), 2) if prompt_eval and prompt_ns else None
    tg_tps = round(float(eval_count) / (float(eval_ns) / 1e9), 2) if eval_count and eval_ns else None
    return pp_tps, tg_tps


def _request(url: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except OSError as exc:
        raise ProbeError(f"{url}: {exc}") from exc


def ps(cfg: dict[str, Any], timeout: float = 30.0) -> list[dict[str, Any]]:
    payload = _request(f"{host(cfg)}/api/ps", None, timeout)
    return list(payload.get("models") or [])


def resident(cfg: dict[str, Any], model: str) -> dict[str, Any] | None:
    for entry in ps(cfg):
        if str(entry.get("name") or entry.get("model") or "") == model:
            return entry
    return None


def unload(cfg: dict[str, Any], model: str, timeout: float = 120.0) -> None:
    """Evict the model, then wait for `ollama ps` to agree. The card is shared."""
    _request(f"{host(cfg)}/api/generate", {"model": model, "keep_alive": 0}, timeout)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if resident(cfg, model) is None:
            return
        time.sleep(0.5)


def unload_all(
    cfg: dict[str, Any],
    timeout: float = 120.0,
    *,
    backend: str = "ollama",
    base_url: str | None = None,
) -> None:
    """An empty card before a measurement, or the delta belongs to someone else."""
    # Always evict Ollama if reachable so shared VRAM is clear before any probe.
    try:
        for entry in ps(cfg, timeout=5.0):
            name = str(entry.get("name") or entry.get("model") or "")
            if name:
                unload(cfg, name, timeout)
    except ProbeError:
        if backend == "ollama":
            raise
    if backend == "openai":
        root = openai_base_url(cfg, base_url).removesuffix("/v1")
        try:
            _request(f"{root}/api/models/unload", {}, timeout=10.0)
        except ProbeError:
            # Standalone llama-server has no llama-swap unload route; ignore cleanly.
            pass


def vram_mib() -> dict[str, int]:
    """The card's own view, which is not the same number as `ollama ps`."""
    try:
        done = subprocess.run(  # fixed argv, no shell
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if done.returncode != 0:
        return {}
    parts = [part.strip() for part in (done.stdout.splitlines() or [""])[0].split(",")]
    if len(parts) < 2:
        return {}
    try:
        used, total = int(float(parts[0])), int(float(parts[1]))
    except ValueError:
        return {}
    result = {"used_mib": used, "total_mib": total}
    if len(parts) > 2:
        try:
            result["temp_c"] = int(float(parts[2]))
        except ValueError:
            pass
    return result


def chat(
    cfg: dict[str, Any],
    model: str,
    messages: list[dict[str, Any]],
    *,
    options: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
    keep_alive: str | int | None = None,
    think: bool | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    backend: str = "ollama",
    base_url: str | None = None,
) -> dict[str, Any]:
    if backend == "openai":
        opts = options or {}
        payload = build_openai_chat_payload(
            model,
            messages,
            temperature=float(opts.get("temperature", 0.0)),
            max_tokens=int(opts.get("num_predict", MAX_TOKENS)),
            tools=tools,
            think=think,
        )
        raw = _request(f"{openai_base_url(cfg, base_url)}/chat/completions", payload, timeout)
        return normalize_openai_reply(raw)
    payload: dict[str, Any] = {
        "model": model,
        "stream": False,
        "messages": messages,
        "options": {"num_predict": MAX_TOKENS, **(options or {})},
    }
    if tools:
        payload["tools"] = tools
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    if think is not None:
        payload["think"] = think
    return _request(f"{host(cfg)}/api/chat", payload, timeout)


def answer(reply: dict[str, Any]) -> str:
    message = reply.get("message") or {}
    return str(message.get("content") or "").strip()


# --------------------------------------------------------------------------
# Scoring (pure, so the tests need no card)
# --------------------------------------------------------------------------
def parse_json_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in a reply, fences and prose tolerated.

    Models that were tuned for chat like to wrap the answer in ```json or open
    with a sentence. Both are fine; a second object, or a truncated one, is not,
    because a router that has to guess which object is the answer has no answer.
    """
    body = (text or "").strip()
    if not body:
        return None
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", body, re.DOTALL)
    if fence:
        body = fence.group(1)
    start = body.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(body)):
        char = body[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    parsed = json.loads(body[start : index + 1])
                except json.JSONDecodeError:
                    return None
                return parsed if isinstance(parsed, dict) else None
    return None


def check_route(payload: dict[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "no JSON object"
    if set(payload) != {"agent", "task"}:
        return False, f"keys were {sorted(payload)}"
    agent, task = payload.get("agent"), payload.get("task")
    if agent not in ROUTE_AGENTS:
        return False, f"agent {agent!r} is not one of {ROUTE_AGENTS}"
    if task not in ROUTE_TASKS:
        return False, f"task {task!r} is not one of {ROUTE_TASKS}"
    return True, "parsed, one agent and one task"


def check_extract(payload: dict[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "no JSON object"
    if set(payload) != set(EXTRACT_KEYS):
        return False, f"keys were {sorted(payload)}"
    name = payload.get(EXTRACT_KEYS[0])
    count = payload.get(EXTRACT_KEYS[1])
    deadline = payload.get(EXTRACT_KEYS[2])
    if not isinstance(name, str) or not name.strip():
        return False, "name was not a string"
    if not isinstance(count, int) or isinstance(count, bool) or not 0 < count < 100000:
        return False, f"count {count!r} was not a positive integer"
    if not isinstance(deadline, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline):
        return False, f"deadline {deadline!r} was not YYYY-MM-DD"
    return True, f"parsed, {EXTRACT_KEYS[0]}, {EXTRACT_KEYS[1]} and date"


CHECKS = {"route": check_route, "extract": check_extract}


def check_tool(reply: dict[str, Any]) -> tuple[bool, str]:
    """A tool call that names the right tool and carries its required arguments."""
    calls = (reply.get("message") or {}).get("tool_calls") or []
    if not calls:
        return False, "no tool call in the reply"
    function = (calls[0] or {}).get("function") or {}
    name = str(function.get("name") or "")
    if name != TOOL_NAME:
        return False, f"called {name!r}"
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return False, "arguments were not JSON"
    if not isinstance(arguments, dict):
        return False, "arguments were not an object"
    missing = [key for key in TOOL_REQUIRED if not str(arguments.get(key) or "").strip()]
    if missing:
        return False, f"missing {missing}"
    # The first required key is the one that must echo the request.
    first_key = TOOL_REQUIRED[0]
    if TOOL_EXPECTED_FIRST not in str(arguments[first_key]).lower():
        return False, f"{first_key} {arguments[first_key]!r} did not come from the request"
    return True, f"called the tool with {TOOL_REQUIRED[0]} and {TOOL_REQUIRED[1]}"


# --------------------------------------------------------------------------
# The measurements
# --------------------------------------------------------------------------
def load_profile(
    cfg: dict[str, Any],
    model: str,
    *,
    context: int = DEFAULT_CONTEXT,
    think: bool | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    backend: str = "ollama",
    base_url: str | None = None,
) -> dict[str, Any]:
    """Cold request (load included), then a warm one, then what stayed resident."""
    _ensure_shop()
    options = {"num_ctx": context, "temperature": 0.0, "num_predict": 48}
    messages = [{"role": "user", "content": "Reply with the single word: ready"}]
    unload_all(cfg, timeout, backend=backend, base_url=base_url)
    before = vram_mib()
    started = time.perf_counter()
    first = chat(
        cfg, model, messages, options=options, think=think, timeout=timeout, backend=backend, base_url=base_url
    )
    cold_s = round(time.perf_counter() - started, 2)
    warm_started = time.perf_counter()
    second = chat(
        cfg, model, messages, options=options, think=think, timeout=timeout, backend=backend, base_url=base_url
    )
    warm_s = round(time.perf_counter() - warm_started, 2)
    entry = resident(cfg, model) or {} if backend == "ollama" else {}
    size = int(entry.get("size") or 0)
    size_vram = int(entry.get("size_vram") or 0)
    after = vram_mib()
    before_used = before.get("used_mib")
    after_used = after.get("used_mib")
    pp_tps, tg_tps = _extract_tps(second)
    if pp_tps is None and tg_tps is None:
        pp_tps, tg_tps = _extract_tps(first)
    return {
        "backend": backend,
        "model": model,
        "context": context,
        "think": think,
        "cold_s": cold_s,
        "warm_s": warm_s,
        "prompt_tok_s": pp_tps,
        "decode_tok_s": tg_tps,
        "answer": answer(first)[:80],
        "thought": bool((first.get("message") or {}).get("thinking")),
        "eval_tokens": int(first.get("eval_count") or 0),
        "api_size_mib": round(size / 1024 / 1024),
        "api_size_vram_mib": round(size_vram / 1024 / 1024),
        "api_gpu_share_pct": round(100 * size_vram / size) if size else 0,
        "context_resident": entry.get("context_length"),
        # The card's own counter is the one that decides what fits; /api/ps
        # reported 2.0 GB resident for a model the card showed holding 10.9 GB.
        "vram_before_mib": before_used,
        "vram_after_mib": after_used,
        "vram_delta_mib": (after_used - before_used) if None not in (before_used, after_used) else None,
        "gpu_total_mib": before.get("total_mib"),
        "temp_c": after.get("temp_c") or before.get("temp_c"),
    }


def json_trials(
    cfg: dict[str, Any],
    model: str,
    *,
    trials: int = DEFAULT_TRIALS,
    context: int = DEFAULT_CONTEXT,
    think: bool | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    backend: str = "ollama",
    base_url: str | None = None,
) -> dict[str, Any]:
    """Every schema, every trial, scored. Temperature 0 would hide the flakiness."""
    options = {"num_ctx": context, "temperature": 0.2}
    rows: list[dict[str, Any]] = []
    decode_samples: list[float] = []
    for schema in SCHEMAS:
        check = CHECKS[str(schema["check"])]
        passed = 0
        failures: list[str] = []
        latencies: list[float] = []
        for _ in range(trials):
            started = time.perf_counter()
            reply = chat(
                cfg,
                model,
                [{"role": "user", "content": schema["prompt"]}],
                options=options,
                think=think,
                timeout=timeout,
                backend=backend,
                base_url=base_url,
            )
            latencies.append(time.perf_counter() - started)
            _, tg = _extract_tps(reply)
            if tg is not None:
                decode_samples.append(tg)
            ok, reason = check(parse_json_object(answer(reply)))
            if ok:
                passed += 1
            elif len(failures) < 3:
                failures.append(reason)
        rows.append(
            {
                "schema": schema["id"],
                "passed": passed,
                "of": trials,
                "rate": round(passed / trials, 3) if trials else 0.0,
                "mean_s": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                "failures": failures,
            }
        )
    total = sum(row["passed"] for row in rows)
    possible = trials * len(SCHEMAS)
    return {
        "trials": trials,
        "passed": total,
        "of": possible,
        "rate": round(total / possible, 3) if possible else 0.0,
        "mean_decode_tok_s": round(sum(decode_samples) / len(decode_samples), 2) if decode_samples else None,
        "schemas": rows,
    }


def tool_trials(
    cfg: dict[str, Any],
    model: str,
    *,
    trials: int = DEFAULT_TRIALS,
    context: int = DEFAULT_CONTEXT,
    think: bool | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    backend: str = "ollama",
    base_url: str | None = None,
) -> dict[str, Any]:
    options = {"num_ctx": context, "temperature": 0.2}
    passed = 0
    failures: list[str] = []
    unsupported = 0
    for _ in range(trials):
        try:
            reply = chat(
                cfg,
                model,
                [{"role": "user", "content": TOOL_PROMPT}],
                options=options,
                tools=[TOOL_SCHEMA],
                think=think,
                timeout=timeout,
                backend=backend,
                base_url=base_url,
            )
        except ProbeError as exc:
            # A model whose template has no tool section answers 400, and that
            # is a fact about the model, not a failed trial.
            if "does not support tools" in str(exc) or "400" in str(exc):
                unsupported += 1
                continue
            raise
        ok, reason = check_tool(reply)
        if ok:
            passed += 1
        elif len(failures) < 3:
            failures.append(reason)
    if unsupported == trials:
        return {"trials": trials, "passed": 0, "of": trials, "rate": 0.0, "supported": False, "failures": failures}
    return {
        "trials": trials,
        "passed": passed,
        "of": trials,
        "rate": round(passed / trials, 3) if trials else 0.0,
        "supported": True,
        "failures": failures,
    }


def smoke(cfg: dict[str, Any], *, timeout: float = 600.0) -> list[dict[str, Any]]:
    """One real turn per roster agent, through the contract, with its own model."""
    _ensure_shop()
    from . import agents as agents_mod

    roster = agents_mod.load_roster()
    rows: list[dict[str, Any]] = []
    for name, spec in roster.agents.items():
        if spec.kind != "model" or spec.model.strip().lower() in ("", "none"):
            rows.append(
                {
                    "agent": name,
                    "model": spec.model,
                    "status": spec.status,
                    "ok": None,
                    "answered": None,
                    "reason": f"{spec.kind} agent: no model turn to run",
                    "duration_ms": 0,
                    "tokens_total": 0,
                }
            )
            continue
        task = spec.tasks[0].id
        report = runner_mod.run_agent(
            cfg,
            name,
            task,
            "Smoke test. In one sentence, name the task you are answering and stop.",
            timeout_s=timeout,
        )
        rows.append(
            {
                "agent": name,
                "model": report.get("model") or spec.model,
                "status": spec.status,
                # `ok` is the contract's verdict and includes the gate; `answered`
                # is only "the model produced text". A routing turn is gated by
                # the verifier tool it may call, and has no artifact to return.
                "ok": bool(report.get("ok")),
                "answered": bool(str(report.get("text") or "").strip()),
                "reason": str(report.get("reason") or "")[:160],
                "duration_ms": int(report.get("duration_ms") or 0),
                "tokens_total": int(report.get("tokens_total") or 0),
            }
        )
    return rows


def run(
    cfg: dict[str, Any],
    model: str,
    *,
    context: int = DEFAULT_CONTEXT,
    trials: int = DEFAULT_TRIALS,
    think: bool | None = None,
    with_smoke: bool = False,
    timeout: float = DEFAULT_TIMEOUT_S,
    backend: str = "ollama",
    base_url: str | None = None,
) -> dict[str, Any]:
    _ensure_shop()
    report: dict[str, Any] = {
        "ok": True,
        "at": datetime.now(UTC).isoformat(),
        "backend": backend,
        "model": model,
        "load": load_profile(
            cfg, model, context=context, think=think, timeout=timeout, backend=backend, base_url=base_url
        ),
        "json": json_trials(
            cfg, model, trials=trials, context=context, think=think, timeout=timeout, backend=backend, base_url=base_url
        ),
        "tools": tool_trials(
            cfg, model, trials=trials, context=context, think=think, timeout=timeout, backend=backend, base_url=base_url
        ),
    }
    if with_smoke:
        report["smoke"] = smoke(cfg, timeout=timeout)
    return report


def save(cfg: dict[str, Any], report: dict[str, Any], *, directory: str | Path | None = None) -> Path:
    _ensure_shop()
    configured = directory or config_mod.get(cfg, "benchmark", "runs_dir", default="benchmark")
    target = Path(configured)
    if not target.is_absolute():
        target = config_mod.data_dir(cfg) / target
    target = target / "probes"
    target.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-z0-9]+", "-", report["model"].lower()).strip("-")
    stamp = report["at"].replace(":", "").replace("-", "")[:15]
    path = target / f"{safe}-{stamp}.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return path


def markdown(report: dict[str, Any]) -> str:
    """One row per measurement, so a doc can quote the run rather than a memory."""
    _ensure_shop()
    load = report.get("load") or {}
    backend = report.get("backend") or load.get("backend") or "ollama"
    rows = [
        "| Measurement | Value |",
        "|---|---|",
        f"| backend | `{backend}` |",
        f"| model | `{report.get('model')}` |",
        f"| context | {load.get('context')} |",
        f"| cold request (load included) | {load.get('cold_s')} s |",
        f"| warm request | {load.get('warm_s')} s |",
        f"| prompt / decode speed | {load.get('prompt_tok_s')} / {load.get('decode_tok_s')} tok/s |",
        f"| thinking tokens in the load turn | {'yes' if load.get('thought') else 'no'} ({load.get('eval_tokens')} tokens) |",
        f"| VRAM the card lost to this model | {load.get('vram_delta_mib')} MiB |",
        f"| Ollama's own report | {load.get('api_size_vram_mib')} MiB of {load.get('api_size_mib')} ({load.get('api_gpu_share_pct')}% GPU) |",
        f"| card used / total | {load.get('vram_after_mib')} / {load.get('gpu_total_mib')} MiB |",
        f"| JSON schema pass | {report['json']['passed']} of {report['json']['of']} ({report['json']['rate']}) |",
        f"| tool-call pass | {report['tools']['passed']} of {report['tools']['of']} ({report['tools']['rate']}) |",
    ]
    for row in report.get("json", {}).get("schemas") or []:
        rows.append(f"| ↳ `{row['schema']}` | {row['passed']}/{row['of']}, mean {row['mean_s']} s |")
    return "\n".join(rows)


_installed_registry: plugin_api.Registry | None = None


def _ensure_extensions() -> None:
    global _installed_registry
    registry = plugin_api.active()
    if registry is _installed_registry:
        return
    _installed_registry = registry
    for extension in registry.probe_extensions.values():
        extension(sys.modules[__name__])


_ensure_shop = _ensure_extensions
