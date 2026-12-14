"""Two-stage local intent router: 0ms prefix fast-path + Ollama JSON Schema routing."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from app_wrapper.config import load_registry
from app_wrapper.router._ollama import post_ollama_generate, resolve_ollama_model

AppKey = Literal["gemini_web", "copilot_web", "local_ollama", "desktop_native"]
ActionKind = Literal[
    "chat",
    "image_generation",
    "quick_search",
    "coding",
    "web_research",
    "summarization",
    "gui_automation",
]
SessionMode = Literal["ephemeral", "sticky"]

_FAST_PATH_PREFIXES: dict[str, tuple[AppKey, ActionKind, str]] = {
    "/gemini": ("gemini_web", "chat", "Fast-path /gemini command prefix"),
    "/img": ("gemini_web", "image_generation", "Fast-path /img command prefix"),
    "/copilot": ("copilot_web", "quick_search", "Fast-path /copilot command prefix"),
    "/local": ("local_ollama", "coding", "Fast-path /local command prefix"),
}

_DEFAULT_ACTION_BY_APP: dict[str, ActionKind] = {
    "gemini_web": "chat",
    "copilot_web": "quick_search",
    "local_ollama": "coding",
    "desktop_native": "gui_automation",
}

_PREFIX_RE = re.compile(r"^\s*(/[A-Za-z0-9_-]+)(?:@[A-Za-z0-9_]+)?(?:\s+(.*))?$", re.DOTALL)
_IMG_INTENT_RE = re.compile(
    r"\b(?:generate|create|make|draw|paint|sketch|render|design)\b.*\b(?:image|picture|photo|logo|icon|illustration|artwork)\b",
    re.IGNORECASE,
)


class RouteDecision(BaseModel):
    """Schema-enforced routing decision for Project Faraday app wrappers."""

    app: AppKey
    action: ActionKind
    session_mode: SessionMode = "ephemeral"
    requires_approval: bool = False
    prompt: str
    reason: str


class IntentRouter:
    """Routes user prompts via 0ms command prefixes or Ollama structured JSON output."""

    def __init__(
        self,
        registry: dict[str, Any] | None = None,
        *,
        registry_path: Path | str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        self._registry_path = Path(registry_path) if registry_path is not None else None
        self._registry_override = registry
        self._http_client = http_client
        self._timeout_s = float(timeout_s)

    @property
    def registry(self) -> dict[str, Any]:
        if self._registry_override is not None:
            return self._registry_override
        return load_registry(self._registry_path)

    def _fast_path(self, prompt: str, session_mode: SessionMode) -> RouteDecision | None:
        match = _PREFIX_RE.match(prompt)
        if not match:
            return None
        prefix = match.group(1).lower()
        spec = _FAST_PATH_PREFIXES.get(prefix)
        if spec is None:
            return None
        app_key, action, reason = spec
        cleaned_prompt = (match.group(2) or "").strip()
        if not cleaned_prompt:
            raise ValueError(f"Command prefix {prefix} requires a non-empty prompt")
        return RouteDecision(
            app=app_key,
            action=action,
            session_mode=session_mode,
            requires_approval=(app_key == "desktop_native"),
            prompt=cleaned_prompt,
            reason=reason,
        )

    def _build_routing_prompt(self, user_prompt: str, reg: dict[str, Any]) -> str:
        apps = reg.get("apps", {})
        app_lines: list[str] = []
        for app_key, info in apps.items():
            if not isinstance(info, dict) or not info.get("enabled", False):
                continue
            caps = ", ".join(str(c) for c in info.get("capabilities", []))
            desc = str(info.get("description") or "").strip()
            app_lines.append(f"- {app_key} (tier={info.get('tier')}, capabilities=[{caps}]): {desc}")

        catalog = "\n".join(app_lines)
        return (
            "You are the intent router for Project Faraday.\n"
            "Select the best target app and action for the user prompt using only enabled apps below.\n"
            "Return JSON matching the provided schema.\n\n"
            f"Enabled apps:\n{catalog}\n\n"
            "Rules:\n"
            "- Keep `prompt` faithful to the user's request.\n"
            "- Set `requires_approval` true if the request touches local sensitive data or desktop_native GUI automation.\n"
            "- Use concise `reason` explaining why this app was chosen.\n\n"
            f"User prompt:\n{user_prompt.strip()}"
        )

    async def _call_ollama(self, user_prompt: str, reg: dict[str, Any], session_mode: SessionMode) -> RouteDecision:
        endpoint = str(reg.get("ollama_endpoint") or "http://127.0.0.1:11434").rstrip("/")
        preferred_model = os.environ.get("FARADAY_WRAPPER_ROUTER_MODEL", "").strip() or str(
            reg.get("router_model") or "gemma4:12b"
        )
        model = (
            preferred_model
            if self._http_client is not None
            else await resolve_ollama_model(endpoint, preferred_model)
        )
        apps = reg.get("apps", {})
        enabled_apps = [k for k, v in apps.items() if isinstance(v, dict) and v.get("enabled", False)]
        schema = RouteDecision.model_json_schema()
        if enabled_apps and isinstance(schema.get("properties"), dict) and "app" in schema["properties"]:
            schema["properties"]["app"]["enum"] = enabled_apps

        payload = {
            "model": model,
            "prompt": self._build_routing_prompt(user_prompt, reg),
            "format": schema,
            "stream": False,
            "options": {"temperature": 0.0},
        }
        resp = await post_ollama_generate(
            endpoint,
            payload,
            http_client=self._http_client,
            timeout_s=self._timeout_s,
        )
        resp.raise_for_status()
        body = resp.json()
        raw_json = body.get("response") if isinstance(body, dict) else ""
        if not isinstance(raw_json, str) or not raw_json.strip():
            raise ValueError("Ollama router returned empty response")
        decision = RouteDecision.model_validate_json(raw_json)
        # Always preserve the user's exact prompt instead of letting the router rewrite/corrupt it.
        updates: dict[str, Any] = {"prompt": user_prompt.strip()}
        if decision.app == "desktop_native" and not decision.requires_approval:
            updates["requires_approval"] = True
        if session_mode != "ephemeral" and decision.session_mode != session_mode:
            updates["session_mode"] = session_mode
        return decision.model_copy(update=updates)

    async def route(
        self,
        prompt: str,
        *,
        preferred_app: str = "auto",
        session_mode: SessionMode = "ephemeral",
    ) -> RouteDecision:
        """Route *prompt* deterministically via prefix/preferred_app or via Ollama schema routing."""
        raw_prompt = str(prompt or "").strip()
        if not raw_prompt:
            raise ValueError("Prompt must be non-empty")

        # Stage 1: 0ms command fast-path
        fast = self._fast_path(raw_prompt, session_mode)
        if fast is not None:
            return fast

        reg = self.registry
        apps = reg.get("apps", {})

        # Explicit caller override (skips Ollama)
        pref = str(preferred_app or "auto").strip()
        if pref and pref != "auto":
            if pref not in apps:
                raise ValueError(f"Unknown preferred_app {pref!r}")
            action = _DEFAULT_ACTION_BY_APP.get(pref, "chat")
            if pref == "gemini_web" and _IMG_INTENT_RE.search(raw_prompt):
                action = "image_generation"
            return RouteDecision(
                app=pref,  # type: ignore[arg-type]
                action=action,
                session_mode=session_mode,
                requires_approval=(pref == "desktop_native"),
                prompt=raw_prompt,
                reason=f"Explicit preferred_app={pref}",
            )

        # Stage 2: Ollama structured JSON Schema classification
        return await self._call_ollama(raw_prompt, reg, session_mode)
