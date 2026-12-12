"""Owner-memory trust by model seat.

Decides how much of the owner's memory may reach a model: a local seat gets the
full block, a hosted seat gets nothing unless its config names a trust level.
The lowest trust across every seat a machine (or one run) could reach decides.
"""

from __future__ import annotations

import hashlib
import re
import urllib.parse
from collections.abc import Iterable
from typing import Any

from . import config as config_mod
from . import memoryfiles, offload, session_extract
from .knowledge import Knowledge
from .workbench import model as workbench_model

TRUST_LEVELS = ("none", "cleaned", "full")


def _rank(level: str) -> int:
    return TRUST_LEVELS.index(level)


def seat_trust(cfg: dict[str, Any], spec: dict[str, Any]) -> str:
    """How much owner memory this seat may see."""
    if "memory_trust" in spec:
        declared = str(spec.get("memory_trust"))
        return declared if declared in TRUST_LEVELS else "none"
    runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
    effective = workbench_model.effective_spec(cfg, spec)
    if spec.get("allow_hosted") or workbench_model._is_hosted(effective, runtime_section):
        return "none"
    return "full"


def seat_usable(cfg: dict[str, Any], spec: dict[str, Any]) -> bool:
    """Whether this seat can be reached at all (enabled and, if needed, keyed)."""
    if spec.get("enabled") is False:
        return False
    env_name = str(spec.get("api_key_env") or "").strip()
    if env_name and not workbench_model.resolve_api_key(cfg, env_name):
        return False
    return True


def _seat_is_hosted(cfg: dict[str, Any], spec: dict[str, Any]) -> bool:
    runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
    return workbench_model._is_hosted(workbench_model.effective_spec(cfg, spec), runtime_section)


def lowest(levels: Iterable[str]) -> str:
    """The lowest trust in `levels`, or "full" when there are none."""
    ranked = [level for level in levels if level in TRUST_LEVELS]
    if not ranked:
        return "full"
    return min(ranked, key=_rank)


def _runtime_fallbacks(runtime_section: dict[str, Any]) -> list[Any]:
    fallbacks = runtime_section.get("fallbacks")
    return fallbacks if isinstance(fallbacks, list) else []


def _fallback_trust(
    cfg: dict[str, Any], spec: Any, runtime_section: dict[str, Any]
) -> str | None:
    """Trust for one runtime fallback, or None when it cannot be reached."""
    if not isinstance(spec, dict) or not seat_usable(cfg, spec):
        return None
    resolved = workbench_model.effective_spec(cfg, spec)
    if workbench_model._is_hosted(resolved, runtime_section) and not runtime_section.get(
        "allow_hosted"
    ):
        return None
    return seat_trust(cfg, spec)


def machine_trust(cfg: dict[str, Any]) -> str:
    """The lowest trust across every seat this machine could send memory to."""
    try:
        runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        default_spec = workbench_model.effective_spec(cfg, {})
        default_spec.pop("allow_hosted", None)
        if runtime_section.get("memory_trust"):
            default_spec["memory_trust"] = runtime_section["memory_trust"]
        # The runtime section's provider decides whether the default seat is hosted.
        if runtime_section.get("provider"):
            default_spec["provider"] = runtime_section["provider"]
        levels = [seat_trust(cfg, default_spec)]
        providers = config_mod.get(cfg, "seats", "chat_providers", default={}) or {}
        if isinstance(providers, dict):
            for spec in providers.values():
                if isinstance(spec, dict) and seat_usable(cfg, spec):
                    levels.append(seat_trust(cfg, spec))
        for spec in _runtime_fallbacks(runtime_section):
            trust = _fallback_trust(cfg, spec, runtime_section)
            if trust is not None:
                levels.append(trust)
        return lowest(levels)
    except Exception:  # noqa: BLE001 - trust must fail closed
        return "none"


def run_trust(
    cfg: dict[str, Any], chat_spec: dict[str, Any] | None, *, private: bool
) -> str:
    """The lowest trust across the seats a single run could use."""
    if private:
        return "full"
    try:
        spec = chat_spec if isinstance(chat_spec, dict) and chat_spec else {}
        levels = [seat_trust(cfg, spec)]
        fallbacks = spec.get("fallbacks")
        for fallback in fallbacks if isinstance(fallbacks, list) else []:
            if isinstance(fallback, dict) and seat_usable(cfg, fallback):
                levels.append(seat_trust(cfg, fallback))
        runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        for fallback in _runtime_fallbacks(runtime_section):
            trust = _fallback_trust(cfg, fallback, runtime_section)
            if trust is not None:
                levels.append(trust)
        return lowest(levels)
    except Exception:  # noqa: BLE001 - trust must fail closed
        return "none"


# -- cleaned copies ---------------------------------------------------------

CLEAN_PROMPT = (
    "Rewrite the text below so it keeps only durable, non-personal knowledge. "
    "Remove names of people; contact details (email, phone, street address) and "
    "exact locations; account, order and money details; file paths, machine "
    "names, IP addresses and chat ids; keys, tokens and passwords; and health, "
    "family and other personal-life details. Keep preferences, how the owner "
    "works, tool choices, and project and coding lessons. Answer with only the "
    "rewritten text.\n\n"
)

_PATTERN_ORDER = (
    "email",
    "phone",
    "home-path",
    "ip",
    "secret",
    "chat-id",
    "sensitive-value",
)

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]"
    r"\d{3,4}(?:[\s.-]\d{2,4})?(?!\d)"
)
_HOME_PATH_RE = re.compile(r"(?:/home/\S+|~/\S+)")
_IP_RE = re.compile(
    r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\d)"
)
_SECRET_RE = re.compile(
    r"(?:api[_-]?key|secret|token|password|passwd|pwd)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{8,}"
    r"|ghp_[A-Za-z0-9]{36}"
    r"|sk-[A-Za-z0-9]{20,}",
    re.IGNORECASE,
)
_CHAT_ID_RE = re.compile(r"chat[_-]?id\s*[:=]?\s*\d+", re.IGNORECASE)


def pattern_hits(text: str, cfg: dict[str, Any]) -> list[str]:
    """Names of privacy patterns found in *text*, in a fixed order, once each."""
    text = text or ""
    hits: list[str] = []
    if _EMAIL_RE.search(text):
        hits.append("email")
    if _PHONE_RE.search(text):
        hits.append("phone")
    if _HOME_PATH_RE.search(text):
        hits.append("home-path")
    if _IP_RE.search(text):
        hits.append("ip")
    if _SECRET_RE.search(text):
        hits.append("secret")
    if _CHAT_ID_RE.search(text):
        hits.append("chat-id")
    try:
        values = offload.sensitive_values(cfg)
    except Exception:  # noqa: BLE001 - the value check is best-effort
        values = []
    if any(value and value in text for value in values):
        hits.append("sensitive-value")
    return [name for name in _PATTERN_ORDER if name in hits]


def source_hash(topic: str, content: str) -> str:
    """Stable digest of the source a cleaned copy was made from."""
    return hashlib.sha256(f"{topic}\n{content}".encode("utf-8")).hexdigest()


def _resolve_model(cfg: dict[str, Any], model: str | None = None) -> str:
    return str(
        model
        or config_mod.get(
            cfg, "models", "roster", "dispatcher", "model", default=session_extract.DEFAULT_MODEL
        )
        or session_extract.DEFAULT_MODEL
    )


def _local_host(cfg: dict[str, Any]) -> str:
    host = str(
        config_mod.get(
            cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434"
        )
    )
    parsed = urllib.parse.urlparse(host if "://" in host else "http://" + host)
    return parsed.hostname or ""


def clean_text(
    cfg: dict[str, Any],
    text: str,
    *,
    client: Any = None,
    model: str | None = None,
) -> tuple[str | None, str]:
    """Rewrite *text* so it can leave the machine, or say why it cannot.

    Returns ``(cleaned, "")`` on success and ``(None, reason)`` otherwise. A model
    exception is not caught: the caller decides whether to stop.
    """
    chosen = _resolve_model(cfg, model)
    prompt = CLEAN_PROMPT + text
    if client is not None:
        raw = client(chosen, prompt)
    else:
        if _local_host(cfg) not in ("localhost", "127.0.0.1", "::1"):
            return None, "cleaning model is not local"
        raw = session_extract._ollama_generate(cfg, chosen, prompt)
    result = str(raw or "").strip()
    if not result:
        return None, "empty"
    hits = pattern_hits(result, cfg)
    if hits:
        return None, "pattern: " + ",".join(hits)
    return result, ""


def _file_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name in memoryfiles.NAMES:
        content = memoryfiles.read(name)
        if content and content.strip():
            items.append(
                {
                    "item_id": f"file:{name}",
                    "kind": "file",
                    "persona_scope": "both",
                    "topic": name,
                    "content": content,
                }
            )
    return items


def refresh(
    cfg: dict[str, Any],
    db_path: Any,
    *,
    client: Any = None,
    limit: int | None = 40,
) -> dict[str, Any]:
    """Bring cleaned copies up to date with documents, rules and memory files."""
    report: dict[str, Any] = {
        "cleaned": 0,
        "dropped": 0,
        "current": 0,
        "remaining": 0,
        "error": "",
    }
    model_name = _resolve_model(cfg)
    with Knowledge(db_path) as knowledge:
        items = [*knowledge.clean_sources(), *_file_items()]
        processed = 0
        for item in items:
            item_id = str(item["item_id"])
            kind = str(item["kind"])
            topic = str(item["topic"])
            content = str(item["content"] or "")
            digest = source_hash(topic, content)
            stored = knowledge.clean_item(item_id)
            if stored is not None and stored.get("source_hash") == digest:
                report["current"] += 1
                continue
            if limit is not None and processed >= limit:
                report["remaining"] += 1
                continue
            processed += 1
            try:
                cleaned_content, content_reason = clean_text(
                    cfg, content, client=client, model=model_name
                )
                cleaned_topic: str | None = topic
                topic_reason = ""
                if cleaned_content is not None and kind == "doc":
                    cleaned_topic, topic_reason = clean_text(
                        cfg, topic, client=client, model=model_name
                    )
                if cleaned_content is None:
                    knowledge.put_clean(
                        item_id,
                        kind=kind,
                        persona_scope=str(item["persona_scope"]),
                        source_hash=digest,
                        topic=topic,
                        content=content,
                        status="dropped",
                        reason=content_reason,
                        model=model_name,
                    )
                    report["dropped"] += 1
                elif cleaned_topic is None:
                    knowledge.put_clean(
                        item_id,
                        kind=kind,
                        persona_scope=str(item["persona_scope"]),
                        source_hash=digest,
                        topic=topic,
                        content=cleaned_content,
                        status="dropped",
                        reason=topic_reason,
                        model=model_name,
                    )
                    report["dropped"] += 1
                else:
                    knowledge.put_clean(
                        item_id,
                        kind=kind,
                        persona_scope=str(item["persona_scope"]),
                        source_hash=digest,
                        topic=cleaned_topic,
                        content=cleaned_content,
                        status="ok",
                        reason="",
                        model=model_name,
                    )
                    report["cleaned"] += 1
            except Exception as exc:  # noqa: BLE001 - a model outage stops the run
                report["error"] = str(exc)
                break
    return report
