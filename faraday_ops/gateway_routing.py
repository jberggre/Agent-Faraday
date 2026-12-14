"""Multi-model & app-wrapper routing for Faraday's inbound Telegram gateway."""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Coroutine
from typing import Any

from . import offload as offload_mod

WRAPPED_ALIASES: dict[str, tuple[str, str]] = {
    "gemini": ("gemini_web", "chat"),
    "gemini_web": ("gemini_web", "chat"),
    "img": ("gemini_web", "image_generation"),
    "image": ("gemini_web", "image_generation"),
    "gemini-img": ("gemini_web", "image_generation"),
    "gemini_img": ("gemini_web", "image_generation"),
    "copilot": ("copilot_web", "quick_search"),
    "copilot_web": ("copilot_web", "quick_search"),
    "local": ("local_ollama", "coding"),
    "local_ollama": ("local_ollama", "coding"),
}

PROVIDER_SHORTCUTS: frozenset[str] = frozenset({"claude", "qwen", "gemma", "antigravity"})

_SLASH_CMD_RE = re.compile(r"^\s*/([A-Za-z0-9_-]+)(?:@[A-Za-z0-9_]+)?(?:\s+(.*))?$", re.DOTALL)
_IMAGE_GEN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:can\s+you\s+)?(?:generate|create|make|draw|render|design)\s+"
    r"(?:me\s+)?(?:an?\s+)?(?:image|picture|photo|illustration|icon|logo|artwork)\s+"
    r"(?:of|showing|with|for)\s+(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
_ASK_TARGET_RE = re.compile(
    r"^\s*(?:please\s+)?(?:ask|use|route\s+to)\s+"
    r"([A-Za-z0-9_.:-]+)\s*(?:to|:|,|\s)\s*(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)

# High-risk actions that must ALWAYS stay with gateway.requires_owner() rather than auto-routing.
_BLOCKED_OWNER_VERBS_RE = re.compile(
    r"\b(?:refund|charge|invoice|purchase|buy|pay|delete|erase|wipe|push|merge|deploy|release|sudo|"
    r"send\s+(?:an?\s+)?(?:email|mail|message|dm|invoice|payment)|post\s+(?:this|it|to)|"
    r"price\s+(?:change|update|increase|drop))\b",
    re.IGNORECASE,
)

_DISPATCHER_LOCK = threading.Lock()
_SHARED_DISPATCHER: Any = None
_LOOP_LOCK = threading.Lock()
_BG_LOOP: asyncio.AbstractEventLoop | None = None
_BG_THREAD: threading.Thread | None = None


def _get_persistent_loop() -> asyncio.AbstractEventLoop:
    """Return a single long-lived background event loop so Playwright CDP objects stay valid across turns."""
    global _BG_LOOP, _BG_THREAD
    with _LOOP_LOCK:
        if _BG_LOOP is not None and not _BG_LOOP.is_closed() and _BG_THREAD is not None and _BG_THREAD.is_alive():
            return _BG_LOOP
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=_runner, name="faraday-gateway-loop", daemon=True)
        thread.start()
        ready.wait(timeout=5.0)
        _BG_LOOP = loop
        _BG_THREAD = thread
        return loop


def get_gateway_dispatcher() -> Any:
    """Return a shared FaradayDispatcher so Chrome CDP locks & circuit states persist."""
    global _SHARED_DISPATCHER
    with _DISPATCHER_LOCK:
        if _SHARED_DISPATCHER is None:
            from app_wrapper.router.dispatcher import FaradayDispatcher

            _SHARED_DISPATCHER = FaradayDispatcher()
        return _SHARED_DISPATCHER


def _run_async(coro: Coroutine[Any, Any, Any]) -> Any:
    """Execute *coro* on the shared persistent background event loop."""
    loop = _get_persistent_loop()
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    return fut.result()


def ollama_endpoint(cfg: dict[str, Any]) -> str:
    models_cfg = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
    raw = str(models_cfg.get("local_ollama_host") or "http://127.0.0.1:11434").strip()
    return raw.rstrip("/") or "http://127.0.0.1:11434"


def configured_offload_providers(cfg: dict[str, Any]) -> list[str]:
    """Return configured offload provider names in declaration order."""
    offload_cfg = cfg.get("offload") if isinstance(cfg.get("offload"), dict) else {}
    raw = offload_cfg.get("providers")
    names: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict) and entry.get("name"):
                names.append(str(entry["name"]))
    elif isinstance(raw, dict):
        for name in raw:
            if name:
                names.append(str(name))
    return names


def list_ollama_models(endpoint: str = "http://127.0.0.1:11434") -> list[str]:
    """Return locally pulled Ollama model tags, or [] if Ollama is unreachable."""
    url = f"{endpoint.rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [str(m.get("name") or "") for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
    except Exception:  # noqa: BLE001 - optional probe when Ollama is stopped
        return []


def _ollama_generate(endpoint: str, model: str, prompt: str, *, timeout_s: float = 120.0) -> str:
    payload = {"model": model, "prompt": prompt, "stream": False}
    req = urllib.request.Request(
        f"{endpoint.rstrip('/')}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data.get("response") or "").strip() if isinstance(data, dict) else ""


def _resolve_ollama_model(target: str, available: list[str]) -> str | None:
    needle = target.strip().lower()
    if not needle:
        return None
    for name in available:
        if name.lower() == needle:
            return name
    for name in available:
        if name.lower().startswith(f"{needle}:") or name.lower().startswith(needle):
            return name
    if ":" in needle:
        return target.strip()
    return None


def _resolve_offload_provider(target: str, configured: list[str]) -> str | None:
    needle = target.strip().lower()
    for name in configured:
        if name.lower() == needle:
            return name
    return None


def has_blocked_owner_action(text: str) -> bool:
    """Return True for high-risk outward/destructive actions that require owner queueing."""
    return bool(_BLOCKED_OWNER_VERBS_RE.search(str(text or "")))


def parse_route_request(cfg: dict[str, Any], text: str) -> dict[str, Any] | None:
    """Parse slash commands or explicit natural-language model/image requests."""
    raw = str(text or "").strip()
    if not raw:
        return None

    m = _SLASH_CMD_RE.match(raw)
    if m:
        cmd = m.group(1).lower()
        rest = (m.group(2) or "").strip()
        if cmd == "models":
            return {"kind": "models"}
        if cmd in ("gemini", "img", "copilot", "local"):
            app_key, action = WRAPPED_ALIASES[cmd]
            return {"kind": "wrapper", "cmd": cmd, "app": app_key, "action": action, "prompt": rest}
        if cmd in ("model", "ask"):
            if not rest:
                return {"kind": "help", "message": "Usage: /model <model_or_provider> <prompt>\nSend /models to list targets."}
            parts = rest.split(None, 1)
            target = parts[0]
            body = parts[1].strip() if len(parts) > 1 else ""
            return {"kind": "target", "target": target, "prompt": body}
        if cmd in PROVIDER_SHORTCUTS:
            return {"kind": "target", "target": cmd, "prompt": rest}
        return None

    img_m = _IMAGE_GEN_RE.match(raw)
    if img_m:
        return {
            "kind": "wrapper",
            "cmd": "img",
            "app": "gemini_web",
            "action": "image_generation",
            "prompt": img_m.group(1).strip(),
        }

    ask_m = _ASK_TARGET_RE.match(raw)
    if ask_m:
        target = ask_m.group(1).strip()
        body = ask_m.group(2).strip()
        target_l = target.lower()
        configured = configured_offload_providers(cfg)
        ollama_models = list_ollama_models(ollama_endpoint(cfg)) if ":" in target_l or target_l in ("gemma", "qwen", "deepseek") else []
        if (
            target_l in WRAPPED_ALIASES
            or _resolve_offload_provider(target_l, configured) is not None
            or _resolve_ollama_model(target_l, ollama_models) is not None
            or ":" in target_l
        ):
            return {"kind": "target", "target": target, "prompt": body}

    return None


def is_explicit_model_or_image_request(cfg: dict[str, Any], text: str) -> bool:
    """Return True if *text* targets a wrapped app, model switcher, or image generator."""
    return parse_route_request(cfg, text) is not None


def format_models_summary(cfg: dict[str, Any], *, ollama_models: list[str] | None = None) -> str:
    """Return a Telegram-friendly summary of wrapped web apps, offload providers, and Ollama models."""
    lines = ["Available targets:"]
    try:
        from app_wrapper.config import load_registry

        reg = load_registry()
        wrapped = [k for k, v in reg.get("apps", {}).items() if isinstance(v, dict) and v.get("enabled", False)]
    except Exception:  # noqa: BLE001 - registry is optional in unit test harnesses
        wrapped = ["gemini_web", "copilot_web", "local_ollama"]
    lines.append(f"- Wrapped apps (CDP/local): {', '.join(wrapped)}")

    offload_names = configured_offload_providers(cfg)
    lines.append(f"- Configured providers: {', '.join(offload_names) if offload_names else 'none'}")

    models = ollama_models if ollama_models is not None else list_ollama_models(ollama_endpoint(cfg))
    lines.append(f"- Local Ollama models: {', '.join(models) if models else 'none detected'}")
    lines.append("")
    lines.append("Shortcuts: /gemini <prompt>, /img <prompt>, /copilot <prompt>, /local <prompt>, /model <name> <prompt>")
    return "\n".join(lines)


def _format_wrapper_failure(app_key: str, error_code: str, error_message: str | None) -> str:
    if error_code == "AUTH_REQUIRED":
        return (
            f"{app_key} requires manual sign-in in the dedicated Faraday Chrome profile "
            "(faraday-chrome-cdp.service), and fallback did not succeed."
        )
    if error_code == "CDP_OFFLINE":
        return "Chrome CDP service (127.0.0.1:9222) is offline. Start faraday-chrome-cdp.service and try again."
    if error_code == "PERMISSION_DENIED":
        return error_message or f"Permission gate blocked running {app_key}."
    detail = f": {error_message}" if error_message else ""
    return f"Wrapped app {app_key} failed ({error_code}){detail}"


def _execute_wrapper(
    dispatcher: Any,
    *,
    app_key: str,
    action: str,
    prompt: str,
    session_mode: str = "ephemeral",
) -> dict[str, Any]:
    from app_wrapper.drivers.base import WrapperErrorCode
    from app_wrapper.router.intent_router import RouteDecision

    decision = RouteDecision(
        app=app_key,  # type: ignore[arg-type]
        action=action,  # type: ignore[arg-type]
        session_mode="sticky" if session_mode == "sticky" else "ephemeral",
        requires_approval=(app_key == "desktop_native"),
        prompt=prompt,
        reason=f"Telegram gateway route -> {app_key}:{action}",
    )
    res = _run_async(dispatcher.dispatch_decision(decision, approved=False))
    code = res.error_code.value if isinstance(res.error_code, WrapperErrorCode) else str(res.error_code)
    artifacts = [str(p) for p in (res.artifacts or []) if p]
    if code == "NONE":
        text = (res.text or "").strip()
        if not text and artifacts:
            text = f"Generated {len(artifacts)} image(s)."
        return {
            "ok": True,
            "text": text or "(completed with no text)",
            "artifacts": artifacts,
            "route": "app_wrapper",
            "model": str(res.app),
            "fallback_used": bool(res.fallback_used),
            "error_code": code,
        }
    return {
        "ok": False,
        "text": _format_wrapper_failure(str(res.app), code, res.error_message),
        "artifacts": artifacts,
        "route": "app_wrapper",
        "model": str(res.app),
        "fallback_used": bool(res.fallback_used),
        "error_code": code,
    }


def route_and_execute(
    cfg: dict[str, Any],
    text: str,
    *,
    env: dict[str, str] | None = None,
    dispatcher: Any = None,
    offload_runner: Callable[..., dict[str, Any]] | None = None,
    ollama_runner: Callable[[str, str, str], str] | None = None,
    ollama_models_loader: Callable[[str], list[str]] | None = None,
) -> dict[str, Any] | None:
    """Execute a Telegram multi-model or image-gen route, returning None for normal agent chat."""
    parsed = parse_route_request(cfg, text)
    if parsed is None:
        return None

    kind = parsed["kind"]
    endpoint = ollama_endpoint(cfg)
    models_fn = ollama_models_loader or list_ollama_models

    if kind == "models":
        return {
            "ok": True,
            "text": format_models_summary(cfg, ollama_models=models_fn(endpoint)),
            "artifacts": [],
            "route": "catalog",
            "model": "catalog",
            "fallback_used": False,
            "error_code": "NONE",
        }

    if kind == "help":
        return {
            "ok": True,
            "text": str(parsed["message"]),
            "artifacts": [],
            "route": "help",
            "model": "",
            "fallback_used": False,
            "error_code": "NONE",
        }

    prompt = str(parsed.get("prompt") or "").strip()
    if not prompt:
        label = str(parsed.get("cmd") or parsed.get("target") or "command")
        return {
            "ok": True,
            "text": f"Please include a prompt after {label}. Example: /{label.lstrip('/')} Explain quantum tunneling",
            "artifacts": [],
            "route": "help",
            "model": "",
            "fallback_used": False,
            "error_code": "NONE",
        }

    if kind == "wrapper":
        active_disp = dispatcher or get_gateway_dispatcher()
        return _execute_wrapper(
            active_disp,
            app_key=str(parsed["app"]),
            action=str(parsed["action"]),
            prompt=prompt,
        )

    # kind == "target"
    target = str(parsed["target"]).strip()
    target_l = target.lower()

    # 1. Wrapped app alias (including gemini, img, copilot, local)
    if target_l in WRAPPED_ALIASES:
        app_key, action = WRAPPED_ALIASES[target_l]
        active_disp = dispatcher or get_gateway_dispatcher()
        return _execute_wrapper(active_disp, app_key=app_key, action=action, prompt=prompt)

    # 2. Faraday offload provider
    provider_name = _resolve_offload_provider(target, configured_offload_providers(cfg))
    if provider_name is not None:
        run_fn = offload_runner or offload_mod.run
        call_env = env if env is not None else dict(os.environ)
        res = run_fn(cfg, provider_name, prompt, env=call_env)
        reply = str(res.get("text") or res.get("reply") or res.get("stdout") or res.get("output") or "").strip()
        if res.get("ok") and reply:
            return {
                "ok": True,
                "text": reply,
                "artifacts": [str(p) for p in (res.get("artifacts") or []) if p],
                "route": "offload",
                "model": str(res.get("provider") or provider_name),
                "fallback_used": False,
                "error_code": "NONE",
            }
        reason = str(res.get("reason") or res.get("stderr") or "provider returned no output").strip()
        return {
            "ok": False,
            "text": f"Provider {provider_name} could not answer: {reason}",
            "artifacts": [],
            "route": "offload",
            "model": provider_name,
            "fallback_used": False,
            "error_code": "PROVIDER_ERROR",
        }

    # 3. Local Ollama model
    ollama_models = models_fn(endpoint)
    resolved_model = _resolve_ollama_model(target, ollama_models)
    if resolved_model is not None:
        gen_fn = ollama_runner or _ollama_generate
        try:
            reply = gen_fn(endpoint, resolved_model, prompt)
            return {
                "ok": True,
                "text": reply or "(empty Ollama response)",
                "artifacts": [],
                "route": "ollama",
                "model": resolved_model,
                "fallback_used": False,
                "error_code": "NONE",
            }
        except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
            return {
                "ok": False,
                "text": f"Local Ollama model {resolved_model} failed: {exc}",
                "artifacts": [],
                "route": "ollama",
                "model": resolved_model,
                "fallback_used": False,
                "error_code": "OLLAMA_ERROR",
            }

    return {
        "ok": True,
        "text": f"Unknown model or provider {target!r}. Send /models to list wrapped apps, configured providers, and local Ollama models.",
        "artifacts": [],
        "route": "unknown_target",
        "model": target,
        "fallback_used": False,
        "error_code": "NONE",
    }
