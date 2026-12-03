"""DeepSeek is an opt-in, paid chat provider: listed, priced, and in no seat until chosen."""

from __future__ import annotations

from pathlib import Path

import yaml

from faraday_ops import seats

CONFIG = Path(__file__).resolve().parents[1] / "config" / "config.yaml"


def _cfg() -> dict:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


def test_deepseek_is_listed_as_a_paid_hosted_provider() -> None:
    spec = _cfg()["seats"]["chat_providers"]["deepseek-flash"]
    assert spec["provider"] == "openai"
    assert spec["base_url"] == "https://api.deepseek.com"
    assert spec["model"] == "deepseek-flash"
    assert spec["api_key_env"] == "DEEPSEEK_API_KEY"
    assert spec["free_tier"] is False
    assert spec["private_ok"] is False
    assert spec["tools_measured"] is False


def test_deepseek_has_a_price_so_spending_is_counted() -> None:
    price = _cfg()["spend"]["prices"]["deepseek-flash"]
    assert price["input"] > 0 and price["output"] > 0


def test_deepseek_is_in_no_seat_until_the_owner_adds_it() -> None:
    for name, seat in _cfg()["seats"]["seats"].items():
        assert "chat:deepseek-flash" not in (seat.get("chat") or []), name


def test_deepseek_is_skipped_without_a_key_and_without_a_cap(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = _cfg()
    cfg.setdefault("offload", {})["secrets_file"] = str(tmp_path / "secrets.env")
    spec = cfg["seats"]["chat_providers"]["deepseek-flash"]
    assert seats._fallbacks(cfg, {}, spec) == "missing environment: DEEPSEEK_API_KEY"

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    assert seats._fallbacks(cfg, {}, spec).startswith("spend: hosted models are off")
