"""Multi-model & app-wrapper routing for Faraday's inbound Telegram gateway."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import threading
import time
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

PROVIDER_SHORTCUTS: frozenset[str] = frozenset({"claude", "qwen", "gemma", "antigravity", "deepseek", "gpt-oss"})
_EMBED_MARKERS = ("embed", "bge-", "minilm", "mxbai")
_OLLAMA_RANK = ("gemma4:12b", "deepseek-r1:14b", "gemma4:26b-a4b", "qwen4:35b-a3b")
_OFFLOAD_FALLBACK_REASONS = ("offload_disabled", "missing_env", "not installed", "disabled", "blocked", "needs sign-in")

_SLASH_CMD_RE = re.compile(r"^\s*/([A-Za-z0-9_-]+)(?:@[A-Za-z0-9_]+)?(?:\s+(.*))?$", re.DOTALL)
_POLITE_LEAD_RE = re.compile(r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?", re.IGNORECASE)
_DRAW_VERB_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?(?:draw|sketch|paint|illustrate)\s+(?:me\s+)?(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
_MEDIA_CREATE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?(?:generate|create|make|render|design)\s+"
    r"(?:me\s+)?(?:an?\s+)?(?:\w+\s+){0,3}"
    r"(?:image|picture|photo|photograph|illustration|icon|logo|artwork|wallpaper|poster|drawing)\b.*$",
    re.IGNORECASE | re.DOTALL,
)
_ASK_TARGET_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?(?:ask|use|route\s+to)\s+"
    r"([A-Za-z0-9_-]+(?::[A-Za-z0-9_.-]+)?)\s*(?:to|:|,|\s)\s*(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)

# High-risk actions that must ALWAYS stay with gateway.requires_owner() on tool-bearing/offload routes.
_BLOCKED_OWNER_VERBS_RE = re.compile(
    r"\b(?:refund|charge|invoice|purchase|buy|pay|delete|erase|wipe|push|merge|deploy|release|sudo|"
    r"publish|upload|send\s+(?:an?\s+)?(?:email|mail|message|dm|invoice|payment)|post\s+(?:this|it|to)|"
    r"price\s+(?:change|update|increase|drop))\b",
    re.IGNORECASE,
)

_DISPATCHER_LOCK = threading.Lock()
_SHARED_DISPATCHER: Any = None
_LOOP_LOCK = threading.Lock()
_BG_LOOP: asyncio.AbstractEventLoop | None = None
_BG_THREAD: threading.Thread | None = None
_TAG_CACHE_LOCK = threading.Lock()
_TAG_CACHE: dict[str, tuple[float, list[str]]] = {}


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


def _run_async(coro: Coroutine[Any, Any, Any], *, timeout_s: float = 180.0) -> Any:
    """Execute *coro* on the shared persistent background event loop with a hard timeout."""
    loop = _get_persistent_loop()
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        return fut.result(timeout=timeout_s)
    except concurrent.futures.TimeoutError as exc:
        fut.cancel()
        raise TimeoutError(f"Wrapped task timed out after {int(timeout_s)}s") from exc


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


def _is_embedding_model(name: str) -> bool:
    lowered = str(name or "").strip().lower()
    return any(tok in lowered for tok in _EMBED_MARKERS)


def list_ollama_models(endpoint: str = "http://127.0.0.1:11434", *, ttl_s: float = 10.0) -> list[str]:
    """Return locally pulled non-embedding Ollama models (cached briefly per endpoint)."""
    base = endpoint.rstrip("/")
    now = time.monotonic()
    with _TAG_CACHE_LOCK:
        cached = _TAG_CACHE.get(base)
        if cached is not None and (now - cached[0]) < ttl_s:
            return list(cached[1])

    url = f"{base}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [
            str(m.get("name") or "")
            for m in data.get("models", [])
            if isinstance(m, dict) and m.get("name") and not _is_embedding_model(str(m.get("name")))
        ]
        with _TAG_CACHE_LOCK:
            _TAG_CACHE[base] = (now, models)
        return list(models)
    except Exception:  # noqa: BLE001 - optional probe when Ollama is stopped
        return []


def _ollama_generate(endpoint: str, model: str, prompt: str, *, timeout_s: float = 120.0) -> str:
    url = f"{endpoint.rstrip('/')}/api/generate"

    def _post(body: dict[str, Any]) -> str:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(data.get("response") or "").strip() if isinstance(data, dict) else ""

    try:
        return _post({"model": model, "prompt": prompt, "stream": False, "think": False})
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            return _post({"model": model, "prompt": prompt, "stream": False})
        raise


def _resolve_ollama_model(target: str, available: list[str]) -> str | None:
    needle = target.strip().rstrip(":.,").lower()
    if not needle:
        return None
    for name in available:
        if name.lower() == needle:
            return name
    # When asking for a family like "gemma", prefer the fast resident rank first.
    matches = [n for n in available if n.lower().startswith(f"{needle}:") or n.lower().startswith(needle)]
    if matches:
        for preferred in _OLLAMA_RANK:
            for m in matches:
                if m.lower() == preferred:
                    return m
        return matches[0]
    return None


def _resolve_offload_provider(target: str, configured: list[str]) -> str | None:
    needle = target.strip().rstrip(":.,").lower()
    for name in configured:
        if name.lower() == needle:
            return name
    return None


def has_blocked_owner_action(text: str) -> bool:
    """Return True for high-risk outward/destructive actions that require owner queueing."""
    return bool(_BLOCKED_OWNER_VERBS_RE.search(str(text or "")))


def is_routed_readonly_qa(parsed: dict[str, Any] | None) -> bool:
    """Return True for wrapped read-only consumer apps/image-gen/catalog that carry zero local tools."""
    if not isinstance(parsed, dict):
        return False
    kind = parsed.get("kind")
    if kind in ("models", "help", "wrapper"):
        return True
    if kind == "target":
        return str(parsed.get("target") or "").strip().lower() in WRAPPED_ALIASES
    return False


def parse_route_request(
    cfg: dict[str, Any],
    text: str,
    *,
    ollama_models_loader: Callable[[str], list[str]] | None = None,
) -> dict[str, Any] | None:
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
        if cmd in WRAPPED_ALIASES:
            app_key, action = WRAPPED_ALIASES[cmd]
            return {"kind": "wrapper", "cmd": cmd, "app": app_key, "action": action, "prompt": rest}
        if cmd in ("model", "ask"):
            if not rest:
                return {"kind": "help", "message": "Usage: /model <model_or_provider> <prompt>\nSend /models to list targets."}
            parts = rest.split(None, 1)
            target = parts[0].rstrip(":.,")
            body = parts[1].strip() if len(parts) > 1 else ""
            return {"kind": "target", "target": target, "prompt": body, "via_model_cmd": True}
        if cmd in PROVIDER_SHORTCUTS:
            return {"kind": "target", "target": cmd, "prompt": rest}
        return None

    if _DRAW_VERB_RE.match(raw) or _MEDIA_CREATE_RE.match(raw):
        cleaned = _POLITE_LEAD_RE.sub("", raw).strip() or raw
        return {
            "kind": "wrapper",
            "cmd": "img",
            "app": "gemini_web",
            "action": "image_generation",
            "prompt": cleaned,
        }

    ask_m = _ASK_TARGET_RE.match(raw)
    if ask_m:
        target = ask_m.group(1).strip().rstrip(":.,")
        body = ask_m.group(2).strip()
        target_l = target.lower()
        configured = configured_offload_providers(cfg)
        if target_l in WRAPPED_ALIASES or _resolve_offload_provider(target_l, configured) is not None:
            return {"kind": "target", "target": target, "prompt": body}
        models_fn = ollama_models_loader or list_ollama_models
        ollama_models = models_fn(ollama_endpoint(cfg))
        if _resolve_ollama_model(target_l, ollama_models) is not None:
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
            f"{app_key} requires manual sign-in in ~/.config/faraday-chrome-profile "
            "(run `systemctl --user start faraday-chrome-cdp.service` to sign in, then close the window)."
        )
    if error_code == "CDP_OFFLINE":
        return "Chrome CDP failed to launch on 127.0.0.1:9222. Check Google Chrome and ~/.config/faraday-chrome-profile."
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
    try:
        res = _run_async(dispatcher.dispatch_decision(decision, approved=False), timeout_s=180.0)
    except TimeoutError as exc:
        return {
            "ok": False,
            "text": f"Wrapped app {app_key} timed out: {exc}",
            "artifacts": [],
            "route": "app_wrapper",
            "model": app_key,
            "fallback_used": False,
            "error_code": "TIMEOUT",
        }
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


def _try_ollama(
    endpoint: str,
    model_name: str,
    prompt: str,
    *,
    ollama_runner: Callable[[str, str, str], str] | None,
    fallback_used: bool = False,
) -> dict[str, Any]:
    gen_fn = ollama_runner or _ollama_generate
    try:
        reply = gen_fn(endpoint, model_name, prompt)
        if not str(reply or "").strip():
            return {
                "ok": False,
                "text": f"Local Ollama model {model_name} returned an empty response.",
                "artifacts": [],
                "route": "ollama",
                "model": model_name,
                "fallback_used": fallback_used,
                "error_code": "OLLAMA_ERROR",
            }
        return {
            "ok": True,
            "text": str(reply).strip(),
            "artifacts": [],
            "route": "ollama",
            "model": model_name,
            "fallback_used": fallback_used,
            "error_code": "NONE",
        }
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
        return {
            "ok": False,
            "text": f"Local Ollama model {model_name} failed: {exc}",
            "artifacts": [],
            "route": "ollama",
            "model": model_name,
            "fallback_used": fallback_used,
            "error_code": "OLLAMA_ERROR",
        }


def route_and_execute(
    cfg: dict[str, Any],
    text: str,
    *,
    parsed: dict[str, Any] | None = None,
    env: dict[str, str] | None = None,
    dispatcher: Any = None,
    offload_runner: Callable[..., dict[str, Any]] | None = None,
    ollama_runner: Callable[[str, str, str], str] | None = None,
    ollama_models_loader: Callable[[str], list[str]] | None = None,
) -> dict[str, Any] | None:
    """Execute a Telegram multi-model or image-gen route, returning None for normal agent chat."""
    route = parsed if parsed is not None else parse_route_request(cfg, text, ollama_models_loader=ollama_models_loader)
    if route is None:
        return None

    kind = route["kind"]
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
            "text": str(route["message"]),
            "artifacts": [],
            "route": "help",
            "model": "",
            "fallback_used": False,
            "error_code": "NONE",
        }

    prompt = str(route.get("prompt") or "").strip()
    if not prompt:
        target_label = str(route.get("cmd") or route.get("target") or "command").lstrip("/")
        example = (
            f"/model {target_label} Explain quantum tunneling"
            if route.get("via_model_cmd")
            else f"/{target_label} Explain quantum tunneling"
        )
        return {
            "ok": True,
            "text": f"Please include a prompt after {target_label}. Example: {example}",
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
            app_key=str(route["app"]),
            action=str(route["action"]),
            prompt=prompt,
        )

    # kind == "target"
    target = str(route["target"]).strip().rstrip(":.,")
    target_l = target.lower()

    # 1. Wrapped app alias (including gemini, img, image, copilot, local)
    if target_l in WRAPPED_ALIASES:
        app_key, action = WRAPPED_ALIASES[target_l]
        active_disp = dispatcher or get_gateway_dispatcher()
        return _execute_wrapper(active_disp, app_key=app_key, action=action, prompt=prompt)

    ollama_models = models_fn(endpoint)

    # 2. Faraday offload provider (enforcing read-only review isolation; fallback to local Ollama if disabled)
    provider_name = _resolve_offload_provider(target, configured_offload_providers(cfg))
    if provider_name is not None:
        run_fn = offload_runner or offload_mod.run
        call_env = env if env is not None else dict(os.environ)
        res = run_fn(cfg, provider_name, prompt, env=call_env, state="review")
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
        if any(tok in reason.lower() for tok in _OFFLOAD_FALLBACK_REASONS):
            local_match = _resolve_ollama_model(target, ollama_models)
            if local_match is not None:
                return _try_ollama(
                    endpoint,
                    local_match,
                    prompt,
                    ollama_runner=ollama_runner,
                    fallback_used=True,
                )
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
    resolved_model = _resolve_ollama_model(target, ollama_models)
    if resolved_model is not None:
        return _try_ollama(endpoint, resolved_model, prompt, ollama_runner=ollama_runner)

    return {
        "ok": False,
        "text": f"Unknown model or provider {target!r}. Send /models to list wrapped apps, configured providers, and local Ollama models.",
        "artifacts": [],
        "route": "unknown_target",
        "model": target,
        "fallback_used": False,
        "error_code": "UNKNOWN_TARGET",
    }
