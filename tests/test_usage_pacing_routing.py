"""With "use all paid usage" on, a paid helper behind pace goes first and one ahead of pace waits."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from faraday_ops import router
from faraday_ops.usage_monitor import monitor
from faraday_ops.usage_monitor.codemode.model import ProviderUsage, UsageWindow

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def _cfg(use_all: bool) -> dict[str, Any]:
    def provider(name: str, family: str) -> dict[str, Any]:
        return {"name": name, "mode": "batch", "command": [name, "{prompt}"], "read_only": True,
                "family": family, "capabilities": ["code", "text"]}

    providers = [provider("qwen", "openrouter"), provider("copilot", "github"), provider("claude", "anthropic")]
    return {
        "offload": {"enabled": True, "chain": ["qwen", "copilot", "claude"], "providers": providers},
        "usage_monitor": {"use_all_paid_usage": use_all},
    }


def _readings(claude_session: float, copilot_week: float) -> None:
    def fetch(spec: dict[str, Any]) -> ProviderUsage:
        if spec["id"] == "claude":
            windows = [UsageWindow("Session · 5h", percent=claude_session, resets_at=NOW + timedelta(minutes=40))]
        else:
            windows = [UsageWindow("Week", percent=copilot_week, resets_at=NOW + timedelta(hours=84))]
        return ProviderUsage(spec["id"], spec["label"], windows=windows)

    monitor.check(_cfg(True), ["claude", "copilot"], reason="startup", fetch=fetch, now=NOW)


def _plan(cfg: dict[str, Any], roles: dict[str, list[str]] | None = None) -> dict[str, Any]:
    return router.plan(cfg, routing={"order": [], "disabled": [], "roles": roles or {}}, now=NOW)


def test_off_the_order_is_left_alone():
    _readings(claude_session=20, copilot_week=90)
    result = _plan(_cfg(False))
    assert result["order"] == ["qwen", "copilot", "claude"]
    assert result["pace"] == {}


def test_on_a_paid_helper_behind_pace_goes_first_and_one_ahead_waits():
    _readings(claude_session=20, copilot_week=90)
    result = _plan(_cfg(True))
    assert result["order"] == ["claude", "qwen", "copilot"]
    assert result["pace"]["claude"]["verdict"] == "push"
    assert result["pace"]["copilot"]["verdict"] == "hold"


def test_on_pacing_only_reorders_the_helpers_the_owner_put_on_a_job():
    _readings(claude_session=20, copilot_week=50)
    result = _plan(_cfg(True))
    assert result["order"][0] == "claude"
    roled = router.plan(_cfg(True), task="review", routing={"order": [], "disabled": [], "roles": {"review": ["qwen", "copilot"]}}, now=NOW)
    assert roled["order"] == ["qwen", "copilot"]  # claude is off for this job, so pacing cannot bring it in


def test_the_automatic_chain_follows_the_same_pace(tmp_path):
    from faraday_ops import offload

    _readings(claude_session=20, copilot_week=90)
    cfg = _cfg(True)
    cfg["offload"]["policy"] = {"enabled": True}
    names, reasons = offload.apply_policy(cfg, ["qwen", "copilot", "claude"], log_dir=tmp_path / "logs", now=NOW)
    assert names == ["claude", "qwen", "copilot"]
    assert "pace" in reasons["copilot"]
    cfg["usage_monitor"]["use_all_paid_usage"] = False
    names, _ = offload.apply_policy(cfg, ["qwen", "copilot", "claude"], log_dir=tmp_path / "logs", now=NOW)
    assert names == ["qwen", "copilot", "claude"]
