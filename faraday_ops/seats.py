"""Seats and routing: choose a chat provider and its delegation roster.

The resolver is a policy layer over the checks the workbench already makes: it
never starts a provider or opens a socket. With no ``seats:`` section it hands
back the configured runtime model unchanged, so existing installs keep their
current behaviour.
"""
from __future__ import annotations

import os
import unicodedata
import re
from dataclasses import dataclass, field
from typing import Any

from . import config as config_mod
from . import offload as offload_mod
from .workbench.model import _is_hosted, effective_spec, resolve_api_key
from .workbench.spend import SpendLedger, SpendRefused

ROUTES = ("auto", "deep", "fast", "private")
IMAGE_HINT = re.compile(r"\.(?:png|jpe?g|gif|webp|bmp|tiff?)(?:$|[^a-z0-9])", re.IGNORECASE)
ATTACHED = re.compile(r"\[Attached image:|\.faraday_attachments/", re.IGNORECASE)
LOOK = re.compile(r"\b(?:look|looks|see|view|describe|inspect|compare|read|check|analy[sz]e|screenshot|what(?:'s| is))\b", re.IGNORECASE)
DEEP_WORDS = ("architecture", "refactor across", "design")
LONG_PROMPT = 4000
SHORT_PROMPT = 120
# Words that ask for something to be made or put right. Length says nothing about that: "build me my own website" is
# short, and went to the quick model (measured 2026-12-01).
WORK = re.compile(
    r"\b(?:build|make|made|create|write|add|fix|change|update|implement|refactor|rename|remove|delete|replace|move|copy|"
    r"convert|redesign|restyle|improve|optimi[sz]e|set ?up|install|generate|design|draw|render|port|rewrite|finish|"
    r"continue|test|tests|debug|broken|breaks|bug|bugs|fail|fails|failing|failed|wrong|error|errors|crash\w*|"
    r"want|need|put|turn|give me|show me|find|look for|check|review|inspect|compare|"
    r"moved|copied|renamed|built|fixed|added|changed|created|removed)\b",
    re.IGNORECASE,
)
PRIVATE_TOOLS = frozenset({"delegate", "web_fetch", "web_search", "mcp_call", "memory_note", "quick_help"})


@dataclass(frozen=True)
class Resolution:
    route: str
    seat: str
    private: bool
    chat_spec: dict[str, Any]
    context_tokens: int | None
    think: Any
    vision_input: bool
    delegate_providers: list[str] = field(default_factory=list)
    reason: str = ""
    skipped: list[str] = field(default_factory=list)


def _section(cfg: dict[str, Any]) -> dict[str, Any]:
    section = config_mod.get(cfg, "seats", default={})
    return section if isinstance(section, dict) else {}


def _runtime(cfg: dict[str, Any]) -> dict[str, Any]:
    section = config_mod.get(cfg, "workbench", "runtime", default={})
    return dict(section) if isinstance(section, dict) else {}


def _fold(text: str) -> str:
    """Case-, width-, ligature-, zero-width- and spacing-insensitive form of `text`."""
    folded = unicodedata.normalize("NFKC", str(text))
    for invisible in ("\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"):
        folded = folded.replace(invisible, "")
    # Spacing is dropped entirely: a keyword split by a zero-width character or an odd gap
    # must still match. Over-matching only makes a run private, which is the safe direction.
    return "".join(folded.casefold().split())


def sensitive(cfg: dict[str, Any], text: str) -> bool:
    """Does `text` contain one of the configured private keywords?"""
    folded = _fold(text)
    return any(
        _fold(word) and _fold(word) in folded
        for word in (_section(cfg).get("private_keywords") or [])
    )


def _effective_env_model() -> str:
    """Return FARADAY_MODEL if set and non-empty."""
    return os.environ.get("FARADAY_MODEL", "").strip()


def _model_matches_provider(pinned: str, spec: dict[str, Any]) -> bool:
    """Does *spec* run the model named by *pinned*?

    ``pinned`` is either a bare model name or ``provider:model``.
    We compare against the provider and model fields of *spec*.
    A prefix before the first colon is treated as a provider name only
    when it actually matches the spec's provider; otherwise the whole
    string is compared as a bare model name.
    """
    if not pinned:
        return False
    pin_provider, _, pin_model = pinned.partition(":")
    spec_provider = str(spec.get("provider") or "ollama").strip().lower()
    spec_model = str(spec.get("model") or "").strip()
    # If the prefix looks like a provider name and matches, use provider:model mode.
    if pin_provider and pin_provider == spec_provider:
        return pin_model == spec_model
    # Otherwise treat the entire pinned string as a bare model name.
    return pinned == spec_model


def _is_private(prompt: str, route: str, project_private: bool, session_private: bool,
                section: dict[str, Any]) -> bool:
    if route == "private" or project_private or session_private:
        return True
    folded = _fold(prompt)
    return any(_fold(word) and _fold(word) in folded for word in (section.get("private_keywords") or []))


def _sees_image(prompt: str, image_hint: bool) -> bool:
    """True when an image is shown: the caller says so, the App attached one, or the owner asks to look at a named one.
    A prompt that only names an image file it wants made (render a preview to x.png) is text."""
    if image_hint:
        return True
    text = str(prompt)
    if ATTACHED.search(text):
        return True
    for match in IMAGE_HINT.finditer(text):
        line = text[: match.start()].rsplit("\n", 1)[-1][-80:]
        if LOOK.search(line):
            return True
    return False


def _ordered_seats(
    section: dict[str, Any], route: str, prompt: str, *, vision: bool = False, mode: str = "build"
) -> list[str]:
    presets = section.get("presets") or {}
    seats = section.get("seats") or {}
    if not isinstance(presets, dict) or not isinstance(seats, dict):
        return []
    if route == "auto":
        names: list[Any] = list(seats)
        for value in presets.values():
            if isinstance(value, list):
                names.extend(value)
    else:
        names = list(presets.get(route) or presets.get("auto") or list(seats))
    ordered = [str(name) for name in names if str(name) in seats]
    if vision and "vision" in seats and "vision" not in ordered:
        ordered = ["vision", *ordered]
    elif vision and "vision" in ordered:
        ordered = ["vision", *[item for item in ordered if item != "vision"]]
    if route not in ("auto", "private") or not ordered or vision:
        return ordered
    lowered = str(prompt).lower()
    short = len(prompt.strip()) <= SHORT_PROMPT
    work = mode == "build" and (not short or WORK.search(prompt) is not None)
    if route == "private":
        return sorted(ordered, key=lambda name: 0 if work and "builder" in name.lower() else 1)
    deep = any(word in lowered for word in DEEP_WORDS) or len(prompt) >= LONG_PROMPT
    fast = not deep and short and not work
    if deep:
        def rank(name: str) -> int:
            low = name.lower()
            if "architect" in low or "deep" in low:
                return 0
            return 1 if "builder" in low else 2
    elif fast:
        def rank(name: str) -> int:
            lowered = name.lower()
            if "quick" in lowered or "fast" in lowered:
                return 0
            return 1 if "dispatcher" in lowered else 2
    elif work:
        def rank(name: str) -> int:
            return 0 if "builder" in name.lower() else 1
    else:
        return ordered
    return sorted(ordered, key=rank)  # stable: unmatched seats keep their configured order


def _fallbacks(cfg: dict[str, Any], section: dict[str, Any], spec: dict[str, Any]) -> str:
    """Why this chat provider cannot be used, or '' when it can."""
    runtime = _runtime(cfg)
    allowed = section.get("_allowed")
    provider = str(effective_spec(cfg, spec).get("provider") or "ollama").strip().lower()
    if allowed is not None and provider not in allowed:
        return "provider is switched off for this project"
    hosted = _is_hosted(effective_spec(cfg, spec), runtime)
    if hosted and section.get("_private"):
        return "hosted provider is not allowed in a private run"
    if not hosted and section.get("_only_off_gpu"):
        return "local GPU provider skipped when off-GPU mode is requested"
    if hosted and not (runtime.get("allow_hosted") or spec.get("allow_hosted")):
        return "hosted provider needs allow_hosted"
    if section.get("_private") and spec.get("private_ok") is False:
        return "provider is not marked private_ok"
    key_env = str(spec.get("api_key_env") or "").strip()
    if key_env and not resolve_api_key(cfg, key_env):
        return f"missing environment: {key_env}"
    if hosted and not spec.get("free_tier"):
        try:
            SpendLedger(cfg).check(str(spec.get("model") or ""))
        except SpendRefused as exc:
            return f"spend: {exc}"
    if section.get("_mode") == "build" and spec.get("tools_measured", True) is not True:
        return "tools: tool calling is not measured for build"
    return ""


def _local_fallbacks(cfg: dict[str, Any], fallbacks: Any) -> list[dict[str, Any]]:
    if not isinstance(fallbacks, list):
        return []
    runtime = _runtime(cfg)
    return [
        dict(spec) for spec in fallbacks
        if isinstance(spec, dict) and not _is_hosted(effective_spec(cfg, {**runtime, **spec}), runtime)
    ]


def _unchanged(cfg: dict[str, Any], private: bool, prompt: str, reason: str,
               skipped: list[str] | None = None) -> Resolution:
    spec = _runtime(cfg)
    if private:
        spec["allow_hosted"] = False
        safe = _local_fallbacks(cfg, spec.get("fallbacks"))
        if _is_hosted(effective_spec(cfg, spec), _runtime(cfg)) and safe:
            spec = {**safe[0], "fallbacks": safe[1:], "allow_hosted": False}
        else:
            spec["fallbacks"] = safe
        reason += "; private runs only use loopback models"
    return Resolution(
        route="auto", seat="", private=private, chat_spec=spec, context_tokens=None,
        think=None, vision_input=_sees_image(prompt, False), delegate_providers=[],
        reason=reason, skipped=list(skipped or []),
    )


def _delegate_providers(cfg: dict[str, Any], names: Any, private: bool,
                        skipped: list[str]) -> list[str]:
    if private:
        return []
    try:
        configured = offload_mod.providers(cfg)
    except offload_mod.OffloadError:
        configured = {}
    allowed: list[str] = []
    for entry in names or []:
        name = str(entry)
        if not name.startswith("cli:"):
            continue
        target = name[4:]
        provider = configured.get(target)
        if provider is None:
            skipped.append(f"{name}: not configured")
        elif provider.blocked_reason:
            skipped.append(f"{name}: blocked: {provider.blocked_reason}")
        else:
            allowed.append(target)
    return allowed


def resolve(
    cfg: dict[str, Any],
    *,
    route: str,
    prompt: str,
    project_private: bool = False,
    session_private: bool = False,
    image_hint: bool = False,
    mode: str = "build",
    only_off_gpu: bool = False,
    allowed_providers: Any = (),
) -> Resolution:
    """Pick the first usable seat in the route's preset, with reasons for skips."""
    route = str(route or "auto").strip().lower()
    if route not in ROUTES:
        route = "auto"
    section = _section(cfg)
    private = _is_private(prompt, route, project_private, session_private, section)
    vision = _sees_image(prompt, image_hint)
    if not section.get("chat_providers") or not section.get("seats"):
        return _unchanged(cfg, private, prompt, "no seats config; workbench.runtime unchanged")

    policy = {
        **section,
        "_private": private,
        "_mode": str(mode).strip().lower(),
        "_only_off_gpu": bool(only_off_gpu and not private),
        "_allowed": frozenset(
            str(name).strip().lower() for name in allowed_providers or () if str(name).strip()
        )
        or None,
    }
    providers = section.get("chat_providers")
    providers = providers if isinstance(providers, dict) else {}
    seats = section.get("seats")
    seats = seats if isinstance(seats, dict) else {}
    skipped: list[str] = []
    runtime = _runtime(cfg)

    # When FARADAY_MODEL is set, try to find a seat whose first usable chat
    # provider runs that model.  If none matches we fall through to the normal
    # route and let the usual rules (private runs, spend caps, missing keys)
    # still apply.
    pinned = _effective_env_model()

    # A forced-private turn (keyword, flagged project, locked session) uses the private preset's
    # seats whatever the selector says, so it lands on a seat meant for private work.
    order_route = "private" if private else ("auto" if only_off_gpu else route)
    for seat_name in _ordered_seats(section, order_route, prompt, vision=vision, mode=policy["_mode"]):
        seat = seats.get(seat_name) or {}
        members = seat.get("chat") or [] if isinstance(seat, dict) else []
        usable: list[dict[str, Any]] = []
        for member in members:
            name = str(member)
            if not name.startswith("chat:"):
                skipped.append(f"{seat_name}: {name} is not a chat: member")
                continue
            key = name[5:]
            spec = providers.get(key)
            if not isinstance(spec, dict):
                skipped.append(f"{name}: not in seats.chat_providers")
                continue
            why = _fallbacks(cfg, policy, spec)
            if why:
                skipped.append(f"{name}: {why}")
                continue
            merged = dict(spec)
            merged.setdefault("provider", "ollama")
            merged.setdefault("model_timeout_s", runtime.get("model_timeout_s"))
            usable.append(merged)
        if not usable:
            skipped.append(f"{seat_name}: no usable chat provider")
            continue
        primary = usable[0]
        chat_spec = {**runtime, **primary}
        chat_spec.pop("fallbacks", None)
        chat_spec["fallbacks"] = usable[1:]
        if vision or seat.get("vision"):
            chat_spec["vision"] = True
        if private:
            chat_spec["allow_hosted"] = False
        think = primary.get("think", chat_spec.get("think"))
        context = primary.get("context_tokens")
        try:
            context = int(context) if context is not None else None
        except (TypeError, ValueError):
            context = None
        delegates = _delegate_providers(cfg, seat.get("delegate") or [], private, skipped)
        # When a pinned model is set via FARADAY_MODEL, only return from this
        # seat if its primary chat provider runs that model.  Otherwise keep
        # looking; if nothing matches we fall through to the normal fallback.
        if pinned and not _model_matches_provider(pinned, primary):
            skipped.append(f"{seat_name}: primary does not run {pinned}")
            continue
        return Resolution(
            route=route, seat=seat_name, private=private, chat_spec=chat_spec,
            context_tokens=context, think=think,
            vision_input=vision or bool(seat.get("vision")) or bool(primary.get("sees_images")),
            delegate_providers=delegates,
            reason=f"{route}: seat {seat_name} via {str(members[0]) if members else 'no chat provider'}",
            skipped=skipped,
        )

    # No seat in the primary route matched a pinned model.  Try every other
    # preset's seats so that FARADAY_MODEL can reach any configured provider.
    if pinned:
        presets = section.get("presets") or {}
        seen: set[str] = set()
        for preset_name, seat_names in presets.items():
            if not isinstance(seat_names, list):
                continue
            for seat_name in seat_names:
                if seat_name in seen:
                    continue
                seen.add(seat_name)
                seat = seats.get(seat_name) or {}
                members = seat.get("chat") or [] if isinstance(seat, dict) else []
                for member in members:
                    name = str(member)
                    if not name.startswith("chat:"):
                        continue
                    key = name[5:]
                    spec = providers.get(key)
                    if not isinstance(spec, dict):
                        continue
                    merged = dict(spec)
                    merged.setdefault("provider", "ollama")
                    merged.setdefault("model_timeout_s", runtime.get("model_timeout_s"))
                    if _model_matches_provider(pinned, merged):
                        # Private runs must never use a hosted model, even when
                        # FARADAY_MODEL names one.
                        if private and str(merged.get("provider") or "ollama").strip().lower() != "ollama":
                            continue
                        # Build a minimal Resolution for this cross-preset match.
                        chat_spec = {**runtime, **merged}
                        chat_spec.pop("fallbacks", None)
                        chat_spec["fallbacks"] = []
                        if private:
                            chat_spec["allow_hosted"] = False
                        return Resolution(
                            route=route, seat=seat_name, private=private,
                            chat_spec=chat_spec, context_tokens=context,
                            think=think,
                            vision_input=vision or bool(seat.get("vision")) or bool(merged.get("sees_images")),
                            delegate_providers=[],
                            reason=f"{route}: seat {seat_name} (cross-preset) via {name}",
                            skipped=skipped,
                        )

    return _unchanged(cfg, private, prompt, "no usable seat; workbench.runtime unchanged", skipped)
