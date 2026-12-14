"""Dispatcher with permission gates, circuit breaking, fallback routing, and per-app locks."""
from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app_wrapper.config import load_registry
from app_wrapper.drivers.base import BaseAppDriver, WrapperErrorCode, WrapperResult
from app_wrapper.router._ollama import post_ollama_generate, resolve_ollama_model
from app_wrapper.router.intent_router import IntentRouter, RouteDecision, SessionMode

_IMMEDIATE_TRIP_ERRORS = frozenset({WrapperErrorCode.AUTH_REQUIRED, WrapperErrorCode.RATE_LIMITED})
_APP_KEY_ALIASES: dict[str, str] = {
    "gemini": "gemini_web",
    "copilot": "copilot_web",
    "local": "local_ollama",
    "desktop": "desktop_native",
}


@dataclass
class CircuitState:
    """Mutable per-app failure & cooldown tracking."""

    failures: int = 0
    tripped_until: float = 0.0
    last_error: str | None = None
    last_error_code: WrapperErrorCode = WrapperErrorCode.NONE


class LocalOllamaDriver(BaseAppDriver):
    """On-device Ollama generation driver used for local tasks and last-resort fallback."""

    def __init__(
        self,
        *,
        endpoint: str = "http://127.0.0.1:11434",
        model: str = "gemma4:12b",
        http_client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self._http_client = http_client
        self._timeout_s = float(timeout_s)

    async def _post_generate(self, payload: dict[str, Any]) -> httpx.Response:
        return await post_ollama_generate(
            self.endpoint,
            payload,
            http_client=self._http_client,
            timeout_s=self._timeout_s,
        )

    async def _resolve_model(self) -> str:
        override = os.environ.get("FARADAY_WRAPPER_LOCAL_MODEL", "").strip()
        if override:
            return override
        return await resolve_ollama_model(self.endpoint, self.model, http_client=self._http_client)

    async def run(
        self,
        prompt: str,
        action: str = "coding",
        session_mode: str = "ephemeral",
    ) -> WrapperResult:
        del action, session_mode
        t0 = time.monotonic()
        model = await self._resolve_model()
        payload = {"model": model, "prompt": prompt, "stream": False}
        try:
            resp = await self._post_generate(payload)
            resp.raise_for_status()
            data = resp.json()
            text = str(data.get("response") or "").strip() if isinstance(data, dict) else ""
            if not text:
                return WrapperResult(
                    app="local_ollama",
                    error_code=WrapperErrorCode.UNKNOWN,
                    error_message=f"Ollama model {model!r} returned an empty response.",
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    metadata={"model": model},
                )
            return WrapperResult(
                app="local_ollama",
                text=text,
                error_code=WrapperErrorCode.NONE,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                metadata={"model": model},
            )
        except httpx.TimeoutException as exc:
            return WrapperResult(
                app="local_ollama",
                error_code=WrapperErrorCode.TIMEOUT,
                error_message=f"Ollama request timed out: {exc}",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - map local HTTP/transport failures cleanly
            return WrapperResult(
                app="local_ollama",
                error_code=WrapperErrorCode.UNKNOWN,
                error_message=f"Ollama local execution failed: {exc}",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )

    async def health_check(self) -> bool:
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(f"{self.endpoint}/api/tags", timeout=2.0)
            else:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    resp = await client.get(f"{self.endpoint}/api/tags")
            return resp.status_code == 200
        except Exception:  # noqa: BLE001 - health check must never raise
            return False


class FaradayDispatcher:
    """Enforces permission gates, circuit breakers, fallbacks, and per-app locking."""

    def __init__(
        self,
        *,
        registry: dict[str, Any] | None = None,
        registry_path: Path | str | None = None,
        router: IntentRouter | None = None,
        drivers: dict[str, BaseAppDriver] | None = None,
        permission_mode: str | None = None,
        cdp_manager: Any = None,
        clock: Callable[[], float] | None = None,
        state_path: Path | str | None = None,
    ) -> None:
        self._registry_path = Path(registry_path) if registry_path is not None else None
        self._registry_override = registry
        self.router = router or IntentRouter(registry=registry, registry_path=self._registry_path)
        self._drivers: dict[str, BaseAppDriver] = dict(drivers or {})
        self._permission_mode_override = permission_mode
        self._cdp = cdp_manager
        self._clock = clock or time.monotonic
        env_state = os.environ.get("FARADAY_WRAPPER_STATE_FILE", "").strip()
        resolved_state = state_path or (env_state if env_state else None)
        self._state_path = Path(resolved_state) if resolved_state is not None else None
        self._circuits: dict[str, CircuitState] = {}
        self._fallback_locks: dict[str, asyncio.Lock] = {}
        self._load_circuits()

    @property
    def registry(self) -> dict[str, Any]:
        if self._registry_override is not None:
            return self._registry_override
        return load_registry(self._registry_path)

    @property
    def permission_mode(self) -> str:
        raw = self._permission_mode_override or self.registry.get("default_permission_mode") or "Smart"
        return str(raw).strip()

    def get_app_lock(self, app_key: str) -> asyncio.Lock:
        """Return a per-app asyncio.Lock so calls to the same app serialize while others run in parallel."""
        if self._cdp is not None:
            return self._cdp.get_app_lock(app_key)
        try:
            from app_wrapper.drivers.cdp_session import get_cdp_manager

            self._cdp = get_cdp_manager(
                str(self.registry.get("cdp_endpoint") or "http://127.0.0.1:9222"),
                registry=self.registry,
            )
            return self._cdp.get_app_lock(app_key)
        except ImportError:
            lock = self._fallback_locks.get(app_key)
            if lock is None:
                lock = asyncio.Lock()
                self._fallback_locks[app_key] = lock
            return lock

    def _get_driver(self, app_key: str) -> BaseAppDriver | None:
        if app_key in self._drivers:
            return self._drivers[app_key]
        reg = self.registry
        app_cfg = reg.get("apps", {}).get(app_key) or {}
        if app_key == "local_ollama":
            drv: BaseAppDriver = LocalOllamaDriver(
                endpoint=str(reg.get("ollama_endpoint") or "http://127.0.0.1:11434"),
                model=str(app_cfg.get("model") or reg.get("router_model") or "gemma4:12b"),
            )
            self._drivers[app_key] = drv
            return drv
        class_path = app_cfg.get("driver_class")
        if not class_path or not isinstance(class_path, str) or "." not in class_path:
            return None
        mod_path, cls_name = class_path.rsplit(".", 1)
        mod = importlib.import_module(mod_path)
        cls = getattr(mod, cls_name)
        if app_cfg.get("tier") == "web_cdp":
            from app_wrapper.drivers.cdp_session import get_cdp_manager

            cdp = self._cdp or get_cdp_manager(
                str(reg.get("cdp_endpoint") or "http://127.0.0.1:9222"),
                registry=reg,
            )
            self._cdp = cdp
            instance = cls(
                cdp_manager=cdp,
                url_match=str(app_cfg.get("url_match") or ""),
                launch_url=str(app_cfg.get("launch_url") or ""),
            )
        else:
            instance = cls()
        self._drivers[app_key] = instance
        return instance

    def _load_circuits(self) -> None:
        if self._state_path is None or not self._state_path.is_file():
            return
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        now_wall = time.time()
        now_mono = float(self._clock())
        for key, item in raw.items():
            if not isinstance(item, dict):
                continue
            wall_until = float(item.get("tripped_wall_until") or 0.0)
            rem = max(0.0, wall_until - now_wall)
            try:
                code = WrapperErrorCode(str(item.get("last_error_code") or "NONE"))
            except ValueError:
                code = WrapperErrorCode.UNKNOWN
            self._circuits[str(key)] = CircuitState(
                failures=int(item.get("failures") or 0),
                tripped_until=(now_mono + rem) if rem > 0 else 0.0,
                last_error=item.get("last_error"),
                last_error_code=code,
            )

    def _save_circuits(self) -> None:
        if self._state_path is None:
            return
        now_wall = time.time()
        now_mono = float(self._clock())
        payload: dict[str, Any] = {}
        for key, st in self._circuits.items():
            rem = max(0.0, st.tripped_until - now_mono)
            payload[key] = {
                "failures": st.failures,
                "tripped_wall_until": (now_wall + rem) if rem > 0 else 0.0,
                "last_error_code": st.last_error_code.value,
                "last_error": st.last_error,
            }
        with contextlib.suppress(OSError):
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)

    def _circuit_config(self) -> tuple[int, float]:
        cb = self.registry.get("circuit_breaker") or {}
        return int(cb.get("failure_threshold", 3)), float(cb.get("cooldown_seconds", 300))

    def _is_circuit_open(self, app_key: str) -> bool:
        self._load_circuits()
        state = self._circuits.get(app_key)
        if state is None:
            return False
        now = float(self._clock())
        if state.tripped_until > now:
            return True
        if state.tripped_until > 0.0 and state.tripped_until <= now:
            # Cooldown expired: close circuit cleanly for half-open retry.
            state.tripped_until = 0.0
            state.failures = 0
            self._save_circuits()
        return False

    def _record_success(self, app_key: str) -> None:
        self._circuits[app_key] = CircuitState()
        self._save_circuits()

    def _record_failure(self, app_key: str, code: WrapperErrorCode, message: str | None) -> bool:
        """Record a failure and return True if the circuit is now open."""
        threshold, cooldown = self._circuit_config()
        state = self._circuits.setdefault(app_key, CircuitState())
        state.failures += 1
        state.last_error_code = code
        state.last_error = message
        if code in _IMMEDIATE_TRIP_ERRORS or state.failures >= threshold:
            state.tripped_until = float(self._clock()) + cooldown
            self._save_circuits()
            return True
        self._save_circuits()
        return False

    def reset_circuit(self, app_key: str) -> dict[str, Any]:
        """Manually reset a tripped circuit breaker for *app_key*."""
        self._load_circuits()
        raw_key = str(app_key or "").strip()
        resolved = _APP_KEY_ALIASES.get(raw_key.lower(), raw_key)
        apps = self.registry.get("apps", {})
        if resolved not in apps:
            return {"ok": False, "app": raw_key, "error": f"Unknown app key {raw_key!r}"}
        self._circuits[resolved] = CircuitState()
        self._save_circuits()
        return {"ok": True, "app": resolved, "state": "closed"}

    def get_circuit_states(self) -> dict[str, dict[str, Any]]:
        """Return non-secret status summary for all tracked circuits and configured apps."""
        self._load_circuits()
        now = float(self._clock())
        apps = self.registry.get("apps", {})
        all_keys = dict.fromkeys([*apps.keys(), *self._circuits.keys()])
        summary: dict[str, dict[str, Any]] = {}
        for key in all_keys:
            st = self._circuits.get(key) or CircuitState()
            is_open = st.tripped_until > now
            summary[key] = {
                "state": "open" if is_open else "closed",
                "failures": st.failures,
                "cooldown_remaining_s": max(0, int(st.tripped_until - now)) if is_open else 0,
                "last_error_code": st.last_error_code.value,
                "last_error": st.last_error,
            }
        return summary

    def _check_permission(
        self,
        app_key: str,
        app_cfg: dict[str, Any],
        decision: RouteDecision,
        driver: BaseAppDriver | None,
        *,
        approved: bool,
    ) -> WrapperResult | None:
        if approved:
            return None
        mode = self.permission_mode
        mode_l = mode.lower()
        tier = str(app_cfg.get("tier") or "")
        driver_needs_approval = bool(getattr(driver, "requires_approval", False))

        if mode_l == "yolo":
            return None
        if mode_l == "smart":
            if tier == "local" and not decision.requires_approval:
                return None
            if tier == "web_cdp" and not decision.requires_approval and not driver_needs_approval:
                return None
            return WrapperResult(
                app=app_key,
                error_code=WrapperErrorCode.PERMISSION_DENIED,
                error_message=f"Permission gate ({mode}) requires approval before running {app_key}.",
                metadata={
                    "permission_mode": mode,
                    "requires_approval": True,
                    "app": app_key,
                    "action": decision.action,
                    "reason": decision.reason,
                },
            )
        # Manual (or unknown fail-closed mode): require approved=True for any non-local app.
        if tier == "local" and not decision.requires_approval:
            return None
        return WrapperResult(
            app=app_key,
            error_code=WrapperErrorCode.PERMISSION_DENIED,
            error_message=f"Permission gate ({mode}) requires explicit approval for {app_key}.",
            metadata={
                "permission_mode": mode,
                "requires_approval": True,
                "app": app_key,
                "action": decision.action,
                "reason": decision.reason,
            },
        )

    def _next_fallback(
        self, apps: dict[str, Any], current_key: str, *, visited: set[str], skip_cdp: bool = False
    ) -> str | None:
        cand = (apps.get(current_key) or {}).get("fallback_to")
        while cand and str(cand) not in visited:
            ckey = str(cand)
            cfg = apps.get(ckey) or {}
            if skip_cdp and cfg.get("tier") == "web_cdp":
                visited.add(ckey)
                cand = cfg.get("fallback_to")
                continue
            return ckey
        return None

    async def dispatch_decision(
        self,
        decision: RouteDecision,
        *,
        approved: bool = False,
    ) -> WrapperResult:
        """Execute a pre-built RouteDecision through permission gates, locks, and fallbacks."""
        reg = self.registry
        apps = reg.get("apps", {})
        current_key: str | None = decision.app
        visited: set[str] = set()
        fallback_used = False
        last_error: WrapperResult | None = None
        prev_tier: str = ""

        while current_key and current_key not in visited:
            visited.add(current_key)
            app_cfg = apps.get(current_key)
            if not isinstance(app_cfg, dict):
                break

            next_key = self._next_fallback(apps, current_key, visited=visited)
            if not app_cfg.get("enabled", False):
                last_error = WrapperResult(
                    app=current_key,
                    error_code=WrapperErrorCode.UNKNOWN,
                    error_message=f"App {current_key!r} is disabled in registry.",
                    fallback_used=fallback_used,
                )
                if next_key:
                    prev_tier = str(app_cfg.get("tier") or "")
                    fallback_used = True
                    current_key = next_key
                    continue
                return last_error

            if self._is_circuit_open(current_key):
                if next_key:
                    prev_tier = str(app_cfg.get("tier") or "")
                    fallback_used = True
                    current_key = next_key
                    continue
                st = self._circuits.get(current_key)
                return WrapperResult(
                    app=current_key,
                    error_code=st.last_error_code if st else WrapperErrorCode.UNKNOWN,
                    error_message=f"Circuit open for {current_key!r} and no fallback available.",
                    fallback_used=fallback_used,
                )

            driver = self._get_driver(current_key)
            eval_decision = decision
            if fallback_used and prev_tier == "at_spi2" and app_cfg.get("tier") == "local":
                eval_decision = decision.model_copy(update={"requires_approval": False})
            denied = self._check_permission(current_key, app_cfg, eval_decision, driver, approved=approved)
            if denied is not None:
                return denied.model_copy(update={"fallback_used": fallback_used})

            if driver is None:
                last_error = WrapperResult(
                    app=current_key,
                    error_code=WrapperErrorCode.UNKNOWN,
                    error_message=f"No driver configured for {current_key!r}.",
                    fallback_used=fallback_used,
                )
                if next_key:
                    prev_tier = str(app_cfg.get("tier") or "")
                    fallback_used = True
                    current_key = next_key
                    continue
                return last_error

            t0 = time.monotonic()
            recheck_open = False
            async with self.get_app_lock(current_key):
                if self._is_circuit_open(current_key):
                    recheck_open = True
                else:
                    try:
                        action = decision.action
                        if fallback_used and current_key == "copilot_web" and action == "image_generation":
                            action = "quick_search"
                        elif fallback_used and current_key == "local_ollama":
                            action = "coding"
                        result = await driver.run(decision.prompt, action=action, session_mode=decision.session_mode)
                    except Exception as exc:  # noqa: BLE001 - isolate driver exceptions into WrapperResult
                        result = WrapperResult(
                            app=current_key,
                            error_code=WrapperErrorCode.UNKNOWN,
                            error_message=f"Driver exception: {exc}",
                            elapsed_ms=int((time.monotonic() - t0) * 1000),
                        )

            if recheck_open:
                if next_key:
                    prev_tier = str(app_cfg.get("tier") or "")
                    fallback_used = True
                    current_key = next_key
                    continue
                st = self._circuits.get(current_key)
                return WrapperResult(
                    app=current_key,
                    error_code=st.last_error_code if st else WrapperErrorCode.UNKNOWN,
                    error_message=f"Circuit open for {current_key!r} and no fallback available.",
                    fallback_used=fallback_used,
                )

            if result.elapsed_ms == 0:
                result = result.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

            if result.error_code == WrapperErrorCode.NONE:
                self._record_success(current_key)
                extra_meta = dict(result.metadata or {})
                if fallback_used and decision.action == "image_generation":
                    extra_meta["image_fallback"] = True
                return result.model_copy(update={"fallback_used": fallback_used, "metadata": extra_meta})

            self._record_failure(current_key, result.error_code, result.error_message)
            last_error = result.model_copy(update={"fallback_used": fallback_used})
            skip_cdp = result.error_code == WrapperErrorCode.CDP_OFFLINE
            fb_key = self._next_fallback(apps, current_key, visited=visited, skip_cdp=skip_cdp)
            if (result.error_code in _IMMEDIATE_TRIP_ERRORS or result.error_code == WrapperErrorCode.CDP_OFFLINE or fallback_used) and fb_key:
                prev_tier = str(app_cfg.get("tier") or "")
                fallback_used = True
                current_key = fb_key
                continue
            return last_error

        return last_error or WrapperResult(
            app=decision.app,
            error_code=WrapperErrorCode.UNKNOWN,
            error_message="No runnable app or fallback found in registry.",
            fallback_used=fallback_used,
        )

    async def dispatch(
        self,
        prompt: str,
        *,
        preferred_app: str = "auto",
        session_mode: SessionMode = "ephemeral",
        approved: bool = False,
    ) -> WrapperResult:
        """Route *prompt* and dispatch through gates, circuit breaker, and fallback chain."""
        try:
            decision = await self.router.route(
                prompt,
                preferred_app=preferred_app,
                session_mode=session_mode,
            )
            router_fallback_reason = ""
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - fall back to local_ollama if Ollama router fails
            router_fallback_reason = str(exc)
            decision = RouteDecision(
                app="local_ollama",
                action="coding",
                session_mode=session_mode,
                requires_approval=False,
                prompt=str(prompt or "").strip(),
                reason=f"Router fallback after error: {exc}",
            )
        res = await self.dispatch_decision(decision, approved=approved)
        if router_fallback_reason:
            meta = dict(res.metadata or {})
            meta["router_fallback"] = router_fallback_reason
            return res.model_copy(update={"fallback_used": True, "metadata": meta})
        return res
