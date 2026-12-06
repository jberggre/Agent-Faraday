"""Pick and call image providers in the owner's configured order.

Reads the top-level ``images:`` section of config.yaml. Nothing is on until a provider id is put in
``images.order``. ``plan`` says which providers are usable right now and why the rest are skipped;
``generate`` calls one provider; ``generate_chain`` walks the usable ones in order, writes a PNG and
records the spend. Every network call and the "does the server answer" probe can be injected, and a
key value never appears in a result or an error message.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import offload
from .spend import SpendLedger, SpendRefused

KINDS = ("gemini", "openai_images", "comfyui")
MAX_PROMPT = 4000
MAX_REFERENCE_BYTES = 10 * 1024 * 1024
_IMAGE_MIME = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"RIFF", "image/webp"),
)


def load_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """The ``images:`` section as ``{"order": [...], "providers": {id: spec}}``; empty when absent."""
    raw = cfg.get("images") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict):
        return {"order": [], "providers": {}}
    order = [item for item in raw.get("order") or [] if isinstance(item, str)]
    providers: dict[str, dict[str, Any]] = {}
    for name, spec in (raw.get("providers") or {}).items():
        if not isinstance(spec, dict) or spec.get("kind") not in KINDS:
            continue
        try:
            price = float(spec.get("price_per_image_usd") or 0)
        except (TypeError, ValueError):
            price = 0.0
        providers[str(name)] = {
            "kind": spec["kind"],
            "model": str(spec.get("model") or ""),
            "base_url": str(spec.get("base_url") or ""),
            "api_key_env": str(spec.get("api_key_env") or ""),
            "price_per_image_usd": price,
            "private_ok": bool(spec.get("private_ok", False)),
        }
    return {"order": order, "providers": providers}


def _key(cfg: dict[str, Any], spec: dict[str, Any], env: dict[str, str] | None) -> str:
    name = spec.get("api_key_env") or ""
    if not name:
        return ""
    source = os.environ if env is None else env
    return str(source.get(name) or offload.read_secrets(cfg).get(name) or "")


def _default_probe(base_url: str) -> bool:
    try:
        with urllib.request.urlopen(base_url, timeout=1.0):
            return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def _default_spend_check(cfg: dict[str, Any]) -> Callable[[str], None]:
    ledger = SpendLedger(cfg)
    return ledger.check


def plan(
    cfg: dict[str, Any],
    *,
    only: list[str] | None = None,
    private: bool = False,
    env: dict[str, str] | None = None,
    probe: Callable[[str], bool] | None = None,
    spend_check: Callable[[str], None] | None = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """(usable ids in order, [(id, reason)] for the skipped ones)."""
    images = load_config(cfg)
    usable: list[str] = []
    skipped: list[tuple[str, str]] = []
    for name in images["order"]:
        if only is not None and name not in only:
            continue
        spec = images["providers"].get(name)
        if spec is None:
            skipped.append((name, "not configured"))
            continue
        if private and not spec["private_ok"]:
            skipped.append((name, "not allowed in a private run"))
            continue
        if spec["api_key_env"] and not _key(cfg, spec, env):
            skipped.append((name, "key not set"))
            continue
        if spec["kind"] == "comfyui" and not (probe or _default_probe)(spec["base_url"]):
            skipped.append((name, "server not running"))
            continue
        if spec["price_per_image_usd"] > 0:
            try:
                (spend_check or _default_spend_check(cfg))(spec["model"])
            except SpendRefused as exc:
                skipped.append((name, f"spend cap reached: {exc}"))
                continue
        usable.append(name)
    return usable, skipped


def pick(cfg: dict[str, Any]) -> str | None:
    """The first configured provider id in the order, or None."""
    images = load_config(cfg)
    return next((name for name in images["order"] if name in images["providers"]), None)


def _post(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json", **headers}
    )
    with urllib.request.urlopen(request, timeout=60.0) as response:
        return json.loads(response.read().decode("utf-8"))


def _read_reference_image(path: str | os.PathLike[str]) -> tuple[str, str]:
    target = Path(path)
    if not target.is_file():
        raise RuntimeError(f"reference image does not exist: {target}")
    raw = target.read_bytes()
    if len(raw) > MAX_REFERENCE_BYTES:
        raise RuntimeError(f"reference image exceeds {MAX_REFERENCE_BYTES} bytes")
    mime = ""
    for magic, kind in _IMAGE_MIME:
        if raw.startswith(magic):
            if magic == b"RIFF" and raw[8:12] != b"WEBP":
                continue
            mime = kind
            break
    if not mime:
        raise RuntimeError("reference image must be PNG, JPEG, or WebP")
    return mime, base64.b64encode(raw).decode("ascii")


def _default_http(
    kind: str,
    spec: dict[str, Any],
    prompt: str,
    size: str,
    key: str,
    *,
    reference_image: str | os.PathLike[str] | None = None,
) -> bytes:
    if kind == "gemini":
        parts: list[dict[str, Any]] = []
        if reference_image is not None:
            mime, encoded = _read_reference_image(reference_image)
            parts.append({"inlineData": {"mimeType": mime, "data": encoded}})
        parts.append({"text": prompt})
        data = _post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{spec['model']}:generateContent",
            {"contents": [{"parts": parts}], "generationConfig": {"responseModalities": ["IMAGE"]}},
            {"x-goog-api-key": key},
        )
        for part in data["candidates"][0]["content"]["parts"]:
            blob = part.get("inlineData") or part.get("inline_data")
            if blob and blob.get("data"):
                return base64.b64decode(blob["data"])
        raise RuntimeError("the reply held no image")
    if kind == "openai_images":
        if reference_image is not None:
            raise RuntimeError(
                "openai_images provider does not support reference_image staging; use a gemini image provider"
            )
        data = _post(
            f"{spec['base_url'].rstrip('/')}/images/generations",
            {"model": spec["model"], "prompt": prompt, "n": 1, "size": size, "response_format": "b64_json"},
            {"Authorization": f"Bearer {key}"},
        )
        return base64.b64decode(data["data"][0]["b64_json"])
    raise NotImplementedError("comfyui is not built yet")


def _scrub(text: str, key: str) -> str:
    return text.replace(key, "***") if key else text


def generate(
    prompt: str,
    *,
    provider_name: str,
    cfg: dict[str, Any],
    size: str = "1024x1024",
    reference_image: str | os.PathLike[str] | None = None,
    http: Callable[..., bytes] | None = None,
    env: dict[str, str] | None = None,
    spend_record: Callable[[str, float], Any] | None = None,
) -> bytes:
    """Call one provider and return the image bytes; records the spend; scrubs the key from errors."""
    spec = load_config(cfg)["providers"].get(provider_name)
    if spec is None:
        raise ValueError(f"unknown image provider: {provider_name}")
    key = _key(cfg, spec, env)
    try:
        caller = http or _default_http
        if reference_image is not None:
            raw = caller(spec["kind"], spec, prompt, size, key, reference_image=reference_image)
        else:
            raw = caller(spec["kind"], spec, prompt, size, key)
    except Exception as exc:  # noqa: BLE001 - re-raised with the key removed
        raise RuntimeError(_scrub(f"{type(exc).__name__}: {exc}", key)) from None
    if spec["price_per_image_usd"] > 0:
        (spend_record or SpendLedger(cfg).record_flat)(spec["model"], spec["price_per_image_usd"])
    return raw


def generate_chain(
    cfg: dict[str, Any],
    prompt: str,
    *,
    size: str = "1024x1024",
    reference_image: str | os.PathLike[str] | None = None,
    private: bool = False,
    out_dir: str | os.PathLike[str],
    only: list[str] | None = None,
    http: Callable[..., bytes] | None = None,
    probe: Callable[[str], bool] | None = None,
    spend_check: Callable[[str], None] | None = None,
    spend_record: Callable[[str, float], Any] | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Try the usable providers in order; write a PNG into ``out_dir``. Never raises."""
    text = str(prompt or "").strip()
    if not text or len(text) > MAX_PROMPT:
        return {"ok": False, "provider": "", "path": "", "reason": f"the prompt must be 1 to {MAX_PROMPT} characters", "tried": []}
    usable, skipped = plan(cfg, only=only, private=private, env=env, probe=probe, spend_check=spend_check)
    if not usable:
        if not load_config(cfg)["order"]:
            reason = "no image provider is switched on"
        else:
            reason = "no image provider is usable: " + "; ".join(f"{n}: {r}" for n, r in skipped)
        return {"ok": False, "provider": "", "path": "", "reason": reason, "tried": []}
    tried: list[dict[str, str]] = []
    for name in usable:
        try:
            kwargs: dict[str, Any] = {
                "provider_name": name,
                "cfg": cfg,
                "size": size,
            }
            if reference_image is not None:
                kwargs["reference_image"] = reference_image
            if http is not None:
                kwargs["http"] = http
            if env is not None:
                kwargs["env"] = env
            if spend_record is not None:
                kwargs["spend_record"] = spend_record
            raw = generate(text, **kwargs)
        except Exception as exc:  # noqa: BLE001
            tried.append({"provider": name, "reason": str(exc)[:300]})
            continue
        folder = Path(out_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"image-{time.strftime('%Y%m%dT%H%M%S')}-{len(list(folder.glob('image-*.png'))) + 1}.png"
        path.write_bytes(raw)
        return {"ok": True, "provider": name, "path": str(path), "reason": "", "tried": tried}
    return {"ok": False, "provider": "", "path": "", "reason": "all providers failed: " + "; ".join(f"{t['provider']}: {t['reason']}" for t in tried), "tried": tried}
