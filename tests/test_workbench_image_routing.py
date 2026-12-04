"""Image routing as the plan specifies it: usable providers, fall-through, spend, no key leaks.

Every HTTP call and probe is injected; nothing reaches the network; files go under tmp_path.
"""
from __future__ import annotations

import pytest

from faraday_ops.workbench import images
from faraday_ops.workbench.spend import SpendLedger, SpendRefused

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def cfg_with(order, **extra):
    providers = {
        "gemini-image": {"kind": "gemini", "model": "m1", "api_key_env": "GEMINI_API_KEY", "price_per_image_usd": 0.04, "private_ok": False},
        "openrouter-image": {"kind": "openai_images", "model": "m2", "base_url": "http://x/v1", "api_key_env": "OPENROUTER_API_KEY", "price_per_image_usd": 0.04, "private_ok": False},
        "local-comfyui": {"kind": "comfyui", "model": "", "base_url": "http://127.0.0.1:8188", "price_per_image_usd": 0, "private_ok": True},
    }
    cfg = {"images": {"order": order, "providers": providers}, "offload": {"secrets_file": "/nonexistent/none.env"}}
    cfg.update(extra)
    return cfg


KEYS = {"GEMINI_API_KEY": "gem-key-123", "OPENROUTER_API_KEY": "or-key-456"}


def ok_spend(model):
    return None


def refuse_spend(model):
    raise SpendRefused("monthly cap reached")


def test_plan_skips_a_missing_key():
    usable, skipped = images.plan(cfg_with(["gemini-image"]), env={}, probe=lambda url: True, spend_check=ok_spend)
    assert usable == []
    assert skipped == [("gemini-image", "key not set")]


def test_plan_skips_a_closed_server_and_keeps_an_open_one():
    cfg = cfg_with(["local-comfyui"])
    assert images.plan(cfg, env={}, probe=lambda url: False, spend_check=ok_spend) == ([], [("local-comfyui", "server not running")])
    assert images.plan(cfg, env={}, probe=lambda url: True, spend_check=ok_spend)[0] == ["local-comfyui"]


def test_plan_skips_a_provider_over_its_cap_but_not_a_free_one():
    cfg = cfg_with(["gemini-image", "local-comfyui"])
    usable, skipped = images.plan(cfg, env=KEYS, probe=lambda url: True, spend_check=refuse_spend)
    assert usable == ["local-comfyui"]
    assert skipped[0][0] == "gemini-image" and "spend cap reached" in skipped[0][1]


def test_plan_in_a_private_run_only_keeps_private_ok_providers():
    cfg = cfg_with(["gemini-image", "local-comfyui"])
    usable, skipped = images.plan(cfg, private=True, env=KEYS, probe=lambda url: True, spend_check=ok_spend)
    assert usable == ["local-comfyui"]
    assert skipped == [("gemini-image", "not allowed in a private run")]


def test_plan_keeps_the_configured_order_and_names_unknown_ids():
    cfg = cfg_with(["openrouter-image", "nope", "gemini-image"])
    usable, skipped = images.plan(cfg, env=KEYS, probe=lambda url: True, spend_check=ok_spend)
    assert usable == ["openrouter-image", "gemini-image"]
    assert skipped == [("nope", "not configured")]


def test_the_shipped_config_has_the_three_providers_and_none_switched_on():
    import yaml
    from pathlib import Path

    section = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "config.yaml").read_text())["images"]
    assert section["order"] == []
    assert set(section["providers"]) == {"gemini-image", "openrouter-image", "local-comfyui"}
    assert section["providers"]["local-comfyui"]["private_ok"] is True


def test_generate_chain_falls_through_to_the_second_provider_and_writes_a_png(tmp_path):
    calls = []

    def http(kind, spec, prompt, size, key):
        calls.append(kind)
        if kind == "gemini":
            raise RuntimeError("boom with gem-key-123 inside")
        return PNG

    recorded = []
    result = images.generate_chain(
        cfg_with(["gemini-image", "openrouter-image"]), "a red cube", out_dir=tmp_path / "out",
        http=http, probe=lambda url: True, spend_check=ok_spend, spend_record=lambda m, usd: recorded.append((m, usd)), env=KEYS,
    )
    assert result["ok"] is True and result["provider"] == "openrouter-image"
    assert calls == ["gemini", "openai_images"]
    assert (tmp_path / "out").is_dir()
    assert open(result["path"], "rb").read() == PNG
    assert recorded == [("m2", 0.04)]
    text = repr(result)
    assert "gem-key-123" not in text and "or-key-456" not in text


def test_generate_chain_records_nothing_for_a_free_provider(tmp_path):
    recorded = []
    result = images.generate_chain(
        cfg_with(["local-comfyui"]), "x", out_dir=tmp_path, http=lambda *a: PNG, probe=lambda url: True,
        spend_check=ok_spend, spend_record=lambda m, usd: recorded.append(m), env={},
    )
    assert result["ok"] is True and recorded == []


def test_generate_chain_with_nothing_switched_on_says_so(tmp_path):
    result = images.generate_chain(cfg_with([]), "x", out_dir=tmp_path, env={})
    assert result["ok"] is False and "no image provider is switched on" in result["reason"]


def test_generate_chain_refuses_an_empty_or_overlong_prompt(tmp_path):
    for bad in ("", "   ", "x" * 4001):
        result = images.generate_chain(cfg_with(["local-comfyui"]), bad, out_dir=tmp_path, http=lambda *a: PNG, probe=lambda u: True, spend_check=ok_spend, env={})
        assert result["ok"] is False and "prompt" in result["reason"]


def test_a_failure_message_never_contains_the_key(tmp_path):
    def http(kind, spec, prompt, size, key):
        raise RuntimeError(f"401 for key {key}")

    result = images.generate_chain(cfg_with(["gemini-image"]), "x", out_dir=tmp_path, http=http, probe=lambda u: True, spend_check=ok_spend, spend_record=lambda m, u: None, env=KEYS)
    assert result["ok"] is False
    assert "gem-key-123" not in repr(result)


def test_comfyui_is_recorded_as_not_built_yet(tmp_path):
    result = images.generate_chain(cfg_with(["local-comfyui"]), "x", out_dir=tmp_path, probe=lambda u: True, spend_check=ok_spend, env={})
    assert result["ok"] is False and "not built yet" in repr(result)


def test_record_flat_adds_one_row_per_image(tmp_path):
    ledger = SpendLedger({"spend": {"monthly_cap_usd": 5}}, path=tmp_path / "w.db")
    ledger.record_flat("m2", 0.04)
    ledger.record_flat("m2", 0.04)
    assert round(ledger.month_total(), 4) == 0.08


def test_single_render_scrubs_the_key_from_errors():
    def http(kind, spec, prompt, size, key):
        raise RuntimeError(f"bad key {key}")

    with pytest.raises(RuntimeError) as err:
        images.generate("x", provider_name="gemini-image", cfg=cfg_with(["gemini-image"]), http=http, env=KEYS)
    assert "gem-key-123" not in str(err.value)
