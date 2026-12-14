"""Unified registry, SecretBroker env scoping, and dispatch for structured provider adapters."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
from typing import Any

from . import paths
from .accounts.microsoft_copilot import CopilotDisabledError, MicrosoftCopilotClient
from .providers_claude import (
    ClaudeCodeAdapter,
    PROFILE_API_ISOLATED,
    PROFILE_SUBSCRIPTION,
)
from .providers_codex_grok import CodexAppServerAdapter, GrokModelProvider
from .providers_conformance import AuthStatus, CapabilityManifest, ProviderRunResult
from .security.hardening import SecretBroker

BASE_ENV_KEYS: tuple[str, ...] = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "USER")


class ProviderRegistryError(ValueError):
    """Raised when an unknown or disabled provider adapter is requested."""


def load_secrets_env_mapping(secrets_path: Path | None = None) -> dict[str, str]:
    """Read key=value entries from secrets.env without exposing or logging values."""
    default_secrets = os.environ.get("FARADAY_SECRETS_ENV", "").strip()
    target = (
        secrets_path
        if secrets_path is not None
        else (Path(default_secrets).expanduser() if default_secrets else Path.home() / ".config" / "faraday" / "secrets.env")
    )
    if not target.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key and val:
            values[key] = val
    return values


def default_secret_broker(*, home: Path | None = None) -> SecretBroker:
    """Return a SecretBroker anchored under *home* (or Faraday's configured home)."""
    root = Path(home) if home is not None else paths.home()
    return SecretBroker(root / "state" / "secret-broker.enc")


def scoped_provider_env(
    allowed_keys: Sequence[str],
    *,
    secrets_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
    home: Path | None = None,
    broker: SecretBroker | None = None,
) -> dict[str, str]:
    """Return a scrubbed child environment exposing only BASE_ENV_KEYS + allowlisted keys."""
    source_env = dict(base_env) if base_env is not None else dict(os.environ)
    file_secrets = load_secrets_env_mapping(secrets_path)
    merged_source = {**source_env, **file_secrets}
    allow = list(dict.fromkeys([*BASE_ENV_KEYS, *(str(k) for k in allowed_keys if str(k))]))
    active_broker = broker if broker is not None else default_secret_broker(home=home)
    return active_broker.scoped_env(allow, base_env=merged_source)


def _copilot_cfg(cfg: Mapping[str, Any]) -> dict[str, Any]:
    accounts = cfg.get("accounts") if isinstance(cfg.get("accounts"), Mapping) else {}
    m365 = accounts.get("microsoft_copilot") if isinstance(accounts.get("microsoft_copilot"), Mapping) else {}
    return dict(m365)


def _grok_cfg(cfg: Mapping[str, Any]) -> dict[str, Any]:
    providers_cfg = cfg.get("providers") if isinstance(cfg.get("providers"), Mapping) else {}
    grok = providers_cfg.get("grok") if isinstance(providers_cfg.get("grok"), Mapping) else {}
    return dict(grok)


def _claude_cfg(cfg: Mapping[str, Any], profile: str) -> dict[str, Any]:
    providers_cfg = cfg.get("providers") if isinstance(cfg.get("providers"), Mapping) else {}
    sub = providers_cfg.get(profile) if isinstance(providers_cfg.get(profile), Mapping) else {}
    return dict(sub)


def _codex_cfg(cfg: Mapping[str, Any]) -> dict[str, Any]:
    providers_cfg = cfg.get("providers") if isinstance(cfg.get("providers"), Mapping) else {}
    codex = providers_cfg.get("codex") if isinstance(providers_cfg.get("codex"), Mapping) else {}
    return dict(codex)


def get_provider_adapter(
    provider_id: str,
    cfg: Mapping[str, Any],
    *,
    secrets_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Any:
    """Instantiate a structured adapter with strict scoped env injection."""
    pid = str(provider_id or "").strip().lower()
    if pid in ("claude_subscription", PROFILE_SUBSCRIPTION):
        spec = _claude_cfg(cfg, PROFILE_SUBSCRIPTION)
        env = scoped_provider_env(
            ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN"),
            secrets_path=secrets_path,
            base_env=base_env,
            home=home,
        )
        return ClaudeCodeAdapter(
            profile=PROFILE_SUBSCRIPTION,
            model=spec.get("model"),
            env=env,
        )
    if pid in ("claude_api", PROFILE_API_ISOLATED):
        spec = _claude_cfg(cfg, PROFILE_API_ISOLATED)
        env = scoped_provider_env(
            ("ANTHROPIC_API_KEY",),
            secrets_path=secrets_path,
            base_env=base_env,
            home=home,
        )
        return ClaudeCodeAdapter(
            profile=PROFILE_API_ISOLATED,
            model=spec.get("model"),
            env=env,
        )
    if pid in ("codex", "codex_app_server"):
        spec = _codex_cfg(cfg)
        env = scoped_provider_env(
            ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME"),
            secrets_path=secrets_path,
            base_env=base_env,
            home=home,
        )
        return CodexAppServerAdapter(
            model=spec.get("model"),
            approval_policy=str(spec.get("approval_policy") or "untrusted"),
            env=env,
        )
    if pid in ("grok", "xai_grok"):
        spec = _grok_cfg(cfg)
        env = scoped_provider_env(
            ("XAI_API_KEY",),
            secrets_path=secrets_path,
            base_env=base_env,
            home=home,
        )
        return GrokModelProvider(
            enabled=bool(spec.get("enabled", False)),
            api_key=env.get("XAI_API_KEY"),
            model=str(spec.get("model") or "grok-3"),
            env=env,
        )
    if pid in ("m365_copilot", "microsoft_copilot"):
        spec = _copilot_cfg(cfg)
        env = scoped_provider_env(
            ("M365_COPILOT_TOKEN",),
            secrets_path=secrets_path,
            base_env=base_env,
            home=home,
        )
        return MicrosoftCopilotClient(
            access_token=str(env.get("M365_COPILOT_TOKEN") or ""),
            enabled=bool(spec.get("enabled", False)),
            tenant_profile=str(spec.get("tenant_profile") or "default"),
        )
    raise ProviderRegistryError(f"unknown structured provider adapter: {provider_id!r}")


def _serialize_auth(auth: AuthStatus) -> dict[str, Any]:
    return auth.to_dict()


def _serialize_manifest(manifest: CapabilityManifest) -> dict[str, Any]:
    return manifest.to_dict()


def _entry_for_adapter(
    adapter_id: str,
    label: str,
    adapter: Any,
    *,
    opt_in: bool,
    enabled: bool,
) -> dict[str, Any]:
    if isinstance(adapter, MicrosoftCopilotClient):
        has_token = bool(getattr(adapter, "_access_token", "").strip())
        return {
            "id": adapter_id,
            "label": label,
            "kind": "enterprise_chat",
            "opt_in": opt_in,
            "enabled": enabled,
            "capabilities": {
                "provider": "m365_copilot",
                "display_name": "Microsoft 365 Copilot (Beta Preview)",
                "streaming": True,
                "sessions": True,
                "permission_bridge": False,
                "structured_events": True,
                "approval_required": True,
                "web_grounding": True,
            },
            "auth": {
                "authenticated": bool(enabled and has_token),
                "profile": adapter.tenant_profile,
                "source": "opt_in_preview",
                "detail": (
                    "Microsoft 365 Copilot beta preview is disabled (opt-in required)."
                    if not enabled
                    else "Ready (beta preview enabled)."
                    if has_token
                    else "Enabled, awaiting Microsoft 365 access token."
                ),
            },
        }
    manifest = adapter.probe()
    auth = adapter.auth_status()
    return {
        "id": adapter_id,
        "label": label,
        "kind": "coding_agent" if adapter_id != "grok" else "model_api",
        "opt_in": opt_in,
        "enabled": enabled,
        "capabilities": _serialize_manifest(manifest),
        "auth": _serialize_auth(auth),
    }


def providers_status(
    cfg: Mapping[str, Any],
    *,
    secrets_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Return status, capabilities, and auth readiness for all structured provider adapters."""
    defs: tuple[tuple[str, str, bool, bool], ...] = (
        (PROFILE_SUBSCRIPTION, "Claude Code (Subscription)", False, True),
        (PROFILE_API_ISOLATED, "Claude Code (Isolated API)", True, bool(_claude_cfg(cfg, PROFILE_API_ISOLATED).get("enabled", True))),
        ("codex", "OpenAI Codex (App Server)", True, bool(_codex_cfg(cfg).get("enabled", False))),
        ("grok", "xAI Grok", True, bool(_grok_cfg(cfg).get("enabled", False))),
        ("m365_copilot", "Microsoft 365 Copilot (Beta)", True, bool(_copilot_cfg(cfg).get("enabled", False))),
    )
    rows: list[dict[str, Any]] = []
    for pid, label, opt_in, enabled in defs:
        adapter = get_provider_adapter(
            pid,
            cfg,
            secrets_path=secrets_path,
            base_env=base_env,
            home=home,
        )
        rows.append(_entry_for_adapter(pid, label, adapter, opt_in=opt_in, enabled=enabled))
    return {"ok": True, "providers": rows}


def dispatch_provider_turn(
    provider_id: str,
    cfg: Mapping[str, Any],
    prompt: str,
    *,
    workspace: Path | None = None,
    secrets_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
    home: Path | None = None,
    **kwargs: Any,
) -> ProviderRunResult | Any:
    """Dispatch a single structured turn through the named adapter with scoped secrets."""
    adapter = get_provider_adapter(
        provider_id,
        cfg,
        secrets_path=secrets_path,
        base_env=base_env,
        home=home,
    )
    if isinstance(adapter, (ClaudeCodeAdapter, CodexAppServerAdapter)):
        cwd = workspace if workspace is not None else Path.cwd()
        return adapter.start_and_run(prompt, cwd, **kwargs)
    if isinstance(adapter, GrokModelProvider):
        messages: Sequence[Mapping[str, Any]] = [{"role": "user", "content": prompt}]
        return adapter.chat(messages, **kwargs)
    if isinstance(adapter, MicrosoftCopilotClient):
        conv_id = str(kwargs.pop("conversation_id", "") or "").strip()
        if not conv_id:
            conv = adapter.create_conversation()
            conv_id = conv.conversation_id
        return adapter.chat(conv_id, prompt, **kwargs)
    raise CopilotDisabledError(f"Unsupported adapter {provider_id!r}")
