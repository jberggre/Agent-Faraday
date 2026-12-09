"""Running one roster agent on the local card, with its brief and nothing else.

The roster says who may do what and `faraday_ops.agents.brief()` says what they
are told. This is the step that actually asks the model and comes back with
text. Without it a delegation is a document: measured 2026-11-20, the front desk
could read the roster, had no way to dispatch, and used the host orchestrator's
own delegation instead - which spawned two more copies of the resident 12B, and
one of them edited a file directly.

Three rules:

1. **One agent, one task, one turn.** No tool loop and no follow-up. The scoped
   brief is the whole system prompt, and `authorize()` refuses anything the
   roster does not own, so the agent cannot roam out of its task.
2. **The context is the agent's, not the session's.** The architect runs at
   16384 tokens because that is where it measured 91% GPU; handing a 14B a 55k
   transcript is what produced the 4-minute stall on the same night.
3. **The answer is text, and text is unverified - unless the task owns the
   gate.** A task that names `verifier_gate.verify_artifact` in its roster
   `tools` has every fenced block in its answer run through that gate before the
   result is returned: `ok` and `verified` are false unless the gate passed every
   block, and an answer with no block passes nothing. The gate is not a paragraph
   in a skill file that a model may skip; for those tasks it is the code path
   that decides `ok`.
"""
from __future__ import annotations

import functools
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from . import agents as agents_mod
from . import config as config_mod
from . import verifier_extras

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_LLAMA_HOST = "http://127.0.0.1:8080/v1"
DEFAULT_TIMEOUT_S = 300.0
DEFAULT_CONTEXT_TOKENS = 8192
DEFAULT_MAX_TOKENS = 1024
DEFAULT_TEMPERATURE = 0.2

Post = Callable[[str, dict[str, Any], float], dict[str, Any]]
Verify = Callable[..., dict[str, Any]]

# One fenced block: ```tag\ncode\n```. The tag decides which verifier runs.
FENCE = re.compile(
    r"^```[ \t]*([A-Za-z0-9_+.-]*)[ \t]*\n(.*?)^```[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
# Fence tags people actually type, mapped to the gate's four languages. Anything
# else is passed through unchanged and the gate refuses it by name.
LANGUAGE_ALIASES = {
    "py": "python",
    "python3": "python",
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "ps1": "powershell",
    "pwsh": "powershell",
}


def _post(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    """One non-streaming call to Ollama's native chat endpoint."""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        return json.loads(response.read().decode("utf-8"))


def host(cfg: dict[str, Any]) -> str:
    configured = str(config_mod.get(cfg, "models", "local_ollama_host", default=DEFAULT_HOST))
    return configured.rstrip("/") or DEFAULT_HOST


def llama_host(cfg: dict[str, Any]) -> str:
    configured = str(config_mod.get(cfg, "models", "local_llama_host", default=DEFAULT_LLAMA_HOST))
    cleaned = configured.strip().rstrip("/") or DEFAULT_LLAMA_HOST
    return cleaned if cleaned.endswith("/v1") else f"{cleaned}/v1"


def settings(cfg: dict[str, Any], agent: str) -> dict[str, Any]:
    """Tuning for one agent, from `models.roster.<agent>` in config.yaml.

    The model name itself comes from `config/agents.yaml`: the roster is the
    contract, so a config value here cannot quietly reassign an agent.
    """
    node = config_mod.get(cfg, "models", "roster", agent, default={}) or {}
    think = node.get("think")
    return {
        "provider": str(node.get("provider") or "ollama").strip().lower(),
        "context_tokens": int(node.get("context_tokens", DEFAULT_CONTEXT_TOKENS)),
        "max_tokens": int(node.get("max_tokens", DEFAULT_MAX_TOKENS)),
        "temperature": float(node.get("temperature", DEFAULT_TEMPERATURE)),
        "keep_alive": node.get("keep_alive"),
        # None means "whatever the model's own template does"; a reasoning model
        # that answers routes wants this off, and only the roster may say so.
        "think": None if think is None else bool(think),
    }


def correction(verdict: dict[str, Any]) -> str:
    """What the model is told after the gate rejected an answer."""
    details = "\n".join(
        f"[{entry['language'] or 'untagged'}] {entry['reason'] or 'rejected'}: {entry['diagnostics']}"
        for entry in verdict.get("artifacts") or []
    )
    return (
        f"verifier_gate rejected that answer: {verdict.get('reason', '')}\n{details}\n"
        "Return the corrected artifact as one fenced block tagged with its language "
        f"({verifier_extras.language_list(('python', 'bash', 'powershell'))}). Nothing else."
    )


def artifacts(text: str) -> list[dict[str, str]]:
    """Every fenced block in an answer, with its tag read as a gate language."""
    blocks: list[dict[str, str]] = []
    for match in FENCE.finditer(text or ""):
        tag = (match.group(1) or "").strip().lower()
        blocks.append({"language": LANGUAGE_ALIASES.get(tag) or verifier_extras.alias(tag) or tag, "code": match.group(2)})
    return blocks


def verifier(*, behavioural: bool = False) -> Verify:
    """The gate itself. Imported here so a task without the gate never loads it."""
    from mcp_servers import verifier_gate

    if behavioural:
        return functools.partial(verifier_gate.verify_artifact, behavioural=True)
    return verifier_gate.verify_artifact


def gate(
    text: str,
    *,
    verify: Verify | None = None,
    model: str = "",
    task_id: str = "",
    behavioural: bool = False,
) -> dict[str, Any]:
    """Run every artifact in an answer through the gate. No artifact, no pass."""
    blocks = artifacts(text)
    if not blocks:
        return {
            "passed": False,
            "artifacts": [],
            "reason": "the answer carried no fenced artifact for verifier_gate to check",
        }
    check = verify or verifier(behavioural=behavioural)
    checked: list[dict[str, Any]] = []
    for block in blocks:
        try:
            verdict = check(
                block["code"],
                block["language"],
                model=model or None,
                task_id=task_id or None,
            )
        except Exception as exc:  # noqa: BLE001 - a broken gate must not pass code
            verdict = {
                "verified": False,
                "reason": "gate_error",
                "diagnostics": f"{type(exc).__name__}: {exc}",
            }
        checked.append(
            {
                "language": block["language"],
                "verified": bool(verdict.get("verified")),
                "reason": str(verdict.get("reason") or ""),
                "next_action": str(verdict.get("next_action") or ""),
                "sha256": str(verdict.get("artifact_sha256") or ""),
                "diagnostics": str(verdict.get("diagnostics") or "")[:1200],
            }
        )
    passed = all(entry["verified"] for entry in checked)
    rejected = [entry["language"] or "<untagged>" for entry in checked if not entry["verified"]]
    return {
        "passed": passed,
        "artifacts": checked,
        "reason": (
            "every artifact passed verifier_gate"
            if passed
            else f"verifier_gate rejected {len(rejected)} of {len(checked)} "
            f"artifact(s): {', '.join(rejected)}"
        ),
    }


def _grounding_context(cfg: dict[str, Any], agent: str) -> str:
    """Compact measured host/roster facts for single-turn architect reviews."""
    if agent != "architect":
        return ""
    lines: list[str] = ["\n\n## Grounded Host & Roster Context"]
    hw = config_mod.get(cfg, "system", "hardware", default={}) or {}
    if isinstance(hw, dict) and hw:
        bits = [
            f"{k}: {hw[k]}"
            for k in ("cpu", "gpu", "vram_gb", "ram_gb", "os")
            if hw.get(k) is not None
        ]
        if bits:
            lines.append("- Host hardware: " + ", ".join(bits))
    roster_cfg = config_mod.get(cfg, "models", "roster", default={}) or {}
    if isinstance(roster_cfg, dict) and roster_cfg:
        parts = []
        for role, node in roster_cfg.items():
            if not isinstance(node, dict):
                continue
            prov = node.get("provider") or "ollama"
            model = node.get("model") or "?"
            ctx = node.get("context_tokens")
            parts.append(f"{role}={model} ({prov}" + (f", ctx={ctx}" if ctx else "") + ")")
        if parts:
            lines.append("- Configured roster: " + "; ".join(parts))
    return "\n".join(lines) if len(lines) > 1 else ""


def run_agent(
    cfg: dict[str, Any],
    agent: str,
    task_id: str,
    request: str,
    *,
    roster: agents_mod.Roster | None = None,
    client: Post | None = None,
    verify: Verify | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Ask one agent its own task. Never raises for a refusal or a dead model."""
    started = time.perf_counter()
    report: dict[str, Any] = {
        "ok": False,
        "agent": agent,
        "task": task_id,
        "model": "",
        "text": "",
        "reason": "",
        "duration_ms": 0,
        "gated": False,
        "artifacts": [],
        "attempts": [],
        "requires_verification": True,
        "artifact_required": True,
        "verified": None,
        # Token accounting, so a sprint's budget is a number rather than a guess.
        "tokens": {"prompt": 0, "completion": 0},
        "tokens_total": 0,
    }
    try:
        active = roster or agents_mod.load_roster()
    except agents_mod.RosterError as exc:
        report["reason"] = str(exc)
        return report

    decision = agents_mod.authorize(active, agent, task_id)
    if not decision["allowed"]:
        report["reason"] = decision["reason"]
        return report

    text = (request or "").strip()
    if not text:
        report["reason"] = "an agent needs a request"
        return report

    spec = active.get(agent)
    if spec.model.strip().lower() in ("", "none"):
        report["reason"] = f"{agent} is deterministic and has no model to run"
        return report
    report["model"] = spec.model

    tuning = settings(cfg, agent)
    # The roster decides whether the gate runs, and how many times it may ask:
    # a task that names the verifier cannot return `ok` on unverified text, and
    # `max_attempts` is the number of turns it gets to fix a rejected answer.
    task = spec.task(task_id)
    gated = agents_mod.VERIFIER_TOOL in task.tools
    requires_artifact = task.requires_artifact
    rounds = max(1, int(spec.max_attempts)) if gated else 1
    single_turn_note = (
        "\n\n## Runtime Mode\n"
        "- This turn runs without a live tool-call loop: answer directly in plain text "
        "(or a single fenced code block if code was requested). Do not emit tool-call "
        "tags/markup, and do not invent execution timings or unprovided hardware specs."
    )
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": agents_mod.brief(active, agent, task_id) + single_turn_note + _grounding_context(cfg, agent),
        },
        {"role": "user", "content": text},
    ]

    provider = tuning.get("provider") or "ollama"
    use_openai = provider in ("llama_cpp", "llama-cpp", "openai")
    url = f"{llama_host(cfg)}/chat/completions" if use_openai else f"{host(cfg)}/api/chat"
    limit = float(timeout_s or DEFAULT_TIMEOUT_S)
    if client is None:
        from . import gpu as gpu_mod

        gpu_mod.prepare_provider_vram(cfg, provider)
    post = client or _post
    attempts: list[dict[str, Any]] = []
    content = ""
    verdict: dict[str, Any] | None = None

    for attempt in range(1, rounds + 1):
        if use_openai:
            payload = {
                "model": spec.model,
                "stream": False,
                "temperature": tuning["temperature"],
                "max_tokens": tuning["max_tokens"],
                "messages": messages,
            }
            if tuning["think"] is False:
                payload["chat_template_kwargs"] = {"enable_thinking": False}
                payload["reasoning_effort"] = "none"
            elif tuning["think"] is True:
                payload["chat_template_kwargs"] = {"enable_thinking": True}
        else:
            payload = {
                "model": spec.model,
                "stream": False,
                "messages": messages,
                "options": {
                    "temperature": tuning["temperature"],
                    "num_ctx": tuning["context_tokens"],
                    "num_predict": tuning["max_tokens"],
                },
            }
            if tuning["keep_alive"]:
                payload["keep_alive"] = tuning["keep_alive"]
            if tuning["think"] is not None:
                payload["think"] = tuning["think"]
        try:
            reply = post(url, payload, limit)
        except (OSError, ValueError, urllib.error.URLError) as exc:
            report["duration_ms"] = int((time.perf_counter() - started) * 1000)
            report["attempts"] = attempts
            report["reason"] = f"the local model is unreachable: {exc}"
            return report

        tokens = report["tokens"]
        if use_openai and "choices" in reply:
            usage = reply.get("usage") or {}
            tokens["prompt"] += int(usage.get("prompt_tokens") or 0)
            tokens["completion"] += int(usage.get("completion_tokens") or 0)
            choices = reply.get("choices") or [{}]
            msg = (choices[0] if isinstance(choices, list) and choices else {}) or {}
            content = str((msg.get("message") or {}).get("content") or "").strip()
        else:
            tokens["prompt"] += int(reply.get("prompt_eval_count") or 0)
            tokens["completion"] += int(reply.get("eval_count") or 0)
            content = str((reply.get("message") or {}).get("content") or "").strip()
        report["tokens_total"] = tokens["prompt"] + tokens["completion"]
        if not gated:
            break
        verdict = gate(
            content,
            verify=verify,
            model=spec.model,
            task_id=task_id,
            behavioural=bool(config_mod.get(cfg, "gate", "behavioural", default=False)),
        )
        if not verdict["passed"] and not requires_artifact and not verdict["artifacts"]:
            # Prose is a complete answer on a conversational task. Anything
            # fenced still went through the gate, so this cannot wave code past.
            verdict = {
                **verdict,
                "passed": True,
                "reason": "no artifact offered, and this task does not require one",
            }
        attempts.append(
            {"attempt": attempt, "verified": verdict["passed"], "reason": verdict["reason"]}
        )
        if (content and verdict["passed"]) or attempt == rounds:
            break
        messages = [
            *messages,
            {"role": "assistant", "content": content or "(no artifact returned)"},
            {"role": "user", "content": correction(verdict)},
        ]

    report["duration_ms"] = int((time.perf_counter() - started) * 1000)
    report["text"] = content
    report["attempts"] = attempts
    report["ok"] = bool(content)
    report["reason"] = (
        "completed; output is unverified"
        if content
        else "the model returned an empty answer"
    )

    report["artifact_required"] = requires_artifact if gated else False
    if gated and verdict is not None:
        report["gated"] = True
        report["artifacts"] = verdict["artifacts"]
        report["requires_verification"] = False
        report["verified"] = verdict["passed"]
        report["ok"] = bool(content) and verdict["passed"]
        report["reason"] = (
            f"completed after {len(attempts)} attempt(s); {verdict['reason']}"
            if report["ok"]
            else (verdict["reason"] if content else "the model returned an empty answer")
        )
    return report
