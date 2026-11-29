"""Hermetic tests for quota pools, telemetry extraction, tier/burn routing, and off-GPU failover."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from faraday_ops import budget, quota_pools, router
from faraday_ops.workbench import delegate
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


def _cfg(tmp_path: Path) -> dict[str, Any]:
    return {
        "data_dir": str(tmp_path / "data"),
        "offload": {
            "enabled": True,
            "log_dir": str(tmp_path / "logs"),
            "chain": ["opencode-zen", "copilot", "antigravity", "faraday-moe"],
            "pools": {
                "copilot": {
                    "label": "Copilot Monthly",
                    "providers": ["copilot", "copilot-review"],
                    "cadence": "monthly",
                    "unit": "requests",
                    "limit": 100,
                    "burn_window_hours": 48,
                    "burn_min_remaining_pct": 25,
                },
                "agy_claude": {
                    "label": "AGY Claude Weekly",
                    "providers": ["claude"],
                    "cadence": "weekly",
                    "unit": "requests",
                    "limit": 100,
                    "burn_window_hours": 12,
                    "burn_min_remaining_pct": 30,
                },
            },
            "providers": [
                {
                    "name": "opencode-zen",
                    "mode": "batch",
                    "command": ["opencode", "run", "{prompt}"],
                    "family": "opencode",
                    "tier": "free_cloud",
                    "json_stdout": "opencode",
                    "zero_retention": True,
                    "read_only": False,
                    "strengths": ["implement", "mechanical"],
                },
                {
                    "name": "opencode-tui",
                    "mode": "tty",
                    "command": ["opencode"],
                    "family": "opencode-tui",
                    "read_only": False,
                },
                {
                    "name": "copilot",
                    "mode": "batch",
                    "command": ["copilot", "-p", "{prompt}"],
                    "family": "github",
                    "tier": "subscription",
                    "usage_file_flag": "--usage-output-file",
                    "read_only": False,
                    "strengths": ["implement", "mechanical"],
                },
                {
                    "name": "copilot-review",
                    "mode": "batch",
                    "command": ["copilot", "-p", "{prompt}"],
                    "family": "github",
                    "tier": "subscription",
                    "read_only": True,
                    "strengths": ["review", "research"],
                },
                {
                    "name": "antigravity",
                    "mode": "batch",
                    "command": ["agy", "-p", "{prompt}"],
                    "family": "google",
                    "tier": "subscription",
                    "read_only": False,
                    "strengths": ["review", "visual", "research"],
                },
                {
                    "name": "claude",
                    "mode": "batch",
                    "command": ["claude", "-p", "{prompt}"],
                    "family": "anthropic",
                    "tier": "subscription",
                    "read_only": False,
                    "strengths": ["review", "integration"],
                },
                {
                    "name": "faraday-moe",
                    "mode": "batch",
                    "command": ["ollama", "run", "qwen3.6:35b-a3b", "{prompt}"],
                    "family": "local",
                    "tier": "local_gpu",
                    "local_gpu": True,
                    "read_only": True,
                },
            ],
        },
    }


def test_extract_opencode_json_collects_text_and_usage() -> None:
    ndjson = "\n".join([
        json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
        json.dumps({"type": "text", "part": {"type": "text", "text": "Hello "}}),
        json.dumps({"type": "text", "part": {"type": "text", "text": "world!"}}),
        json.dumps({
            "type": "step_finish",
            "part": {
                "type": "step-finish",
                "cost": 0,
                "tokens": {"total": 120, "input": 100, "output": 20, "reasoning": 0, "cache": {"read": 50, "write": 0}},
            },
        }),
    ])
    text, usage = quota_pools.extract_opencode_json(ndjson)
    assert text == "Hello world!"
    assert usage is not None
    assert usage["source"] == "reported"
    assert usage["prompt_tokens"] == 100
    assert usage["completion_tokens"] == 20
    assert usage["cache_read_tokens"] == 50
    assert usage["total_tokens"] == 120
    assert usage["cost_usd"] == 0.0

    plain_text, plain_usage = quota_pools.extract_opencode_json("Traceback: boom")
    assert plain_text == "Traceback: boom"
    assert plain_usage is None


def test_extract_copilot_usage_and_pool_reset(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(
        json.dumps({
            "totalPremiumRequestCost": 2,
            "totalNanoAiu": 1500,
            "currentModel": "mai-code-2-flash",
            "tokenDetails": {
                "input": {"tokenCount": 300},
                "cache_read": {"tokenCount": 200},
                "output": {"tokenCount": 40},
            },
        }),
        encoding="utf-8",
    )
    parsed = quota_pools.extract_copilot_usage(usage_file)
    assert parsed is not None
    assert parsed["premium_requests"] == 2.0
    assert parsed["nano_aiu"] == 1500
    assert parsed["prompt_tokens"] == 300
    assert parsed["completion_tokens"] == 40
    assert parsed["model"] == "mai-code-2-flash"

    t0 = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    quota_pools.update_pool_snapshot(
        cfg, "copilot", used=10, limit=100, resets_at=(t0 + timedelta(hours=24)).isoformat(), now=t0
    )
    quota_pools.record_cli_usage(cfg, "copilot", usage=parsed, ok=True, now=t0 + timedelta(minutes=5))
    status = {row["id"]: row for row in quota_pools.pool_status(cfg, now=t0 + timedelta(minutes=6))}
    assert status["copilot"]["used"] == 12.0
    assert status["copilot"]["remaining_pct"] == 88.0
    assert status["copilot"]["burn_active"] is True

    # Advancing past reset clears `used` on next recorded call.
    after_reset = t0 + timedelta(hours=25)
    quota_pools.record_cli_usage(cfg, "copilot", usage=parsed, ok=True, now=after_reset)
    status_after = {row["id"]: row for row in quota_pools.pool_status(cfg, now=after_reset)}
    assert status_after["copilot"]["used"] == 2.0


def test_importance_and_expiring_burn_order_providers(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    normal = router.plan(cfg, need=["code", "write"], task="implement", importance="normal", routing={})
    assert normal["order"][:2] == ["opencode-zen", "copilot"]

    high = router.plan(cfg, need=["code", "write"], task="review", importance="high", routing={})
    assert high["order"][0] in ("antigravity", "claude")

    # Mark Claude pool as about to reset with 60% unused -> promoted to #1 even for normal tasks.
    now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    quota_pools.update_pool_snapshot(
        cfg, "agy_claude", remaining_pct=60.0, resets_at=(now + timedelta(hours=4)).isoformat(), now=now
    )
    burn = router.plan(cfg, need=["code", "write"], task="implement", importance="normal", now=now, routing={})
    assert burn["order"][0] == "claude"
    assert "agy_claude" in burn["burn_pools"]


def test_delegate_excludes_tty_and_selects_readonly_copilot_review(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    write_eligible = delegate.choose(cfg, ["write"], None, task="implement", importance="normal")
    assert "opencode-tui" not in write_eligible
    assert write_eligible[:2] == ["opencode-zen", "copilot"]

    ro_eligible = delegate.choose(cfg, [], None, task="review", importance="normal")
    assert "copilot-review" in ro_eligible
    assert "copilot" not in ro_eligible
    # Local GPU model is last in non-local read-only delegation to conserve GPU minutes.
    assert ro_eligible[-1] == "faraday-moe"


def test_runtime_fails_over_off_gpu_when_daily_cap_spent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    cfg = {
        "data_dir": str(tmp_path / "data"),
        "daemon": {"gpu_minutes_per_day": 10},
        "workbench": {"runtime": {"provider": "ollama", "model": "gemma4:12b", "allow_hosted": True}},
        "seats": {
            "chat_providers": {
                "local": {"provider": "ollama", "model": "gemma4:12b", "private_ok": True, "tools_measured": True},
                "free-cloud": {
                    "provider": "openai",
                    "base_url": "https://openrouter.ai/api/v1",
                    "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
                    "api_key_env": "OPENROUTER_API_KEY",
                    "free_tier": True,
                    "allow_hosted": True,
                    "private_ok": False,
                    "tools_measured": True,
                },
            },
            "seats": {
                "dispatcher": {"chat": ["chat:local", "chat:free-cloud"], "delegate": []},
                "offgpu": {"chat": ["chat:free-cloud"], "delegate": []},
            },
            "presets": {"auto": ["dispatcher", "offgpu"], "private": ["dispatcher"]},
        },
    }
    budget_path = tmp_path / "budget.json"
    day = budget.local_day(cfg)
    budget.save_state(cfg, {"day": day, "minutes": 50.0, "extra_minutes": 0.0}, path=budget_path)
    store = WorkbenchStore(tmp_path / "wb.db")
    seen_specs: list[dict[str, Any]] = []

    def factory(run_cfg: dict[str, Any], _agent: str):
        seen_specs.append(dict(run_cfg["workbench"]["runtime"]))
        return FakeModel([ModelReply(text="delegated cleanly off GPU")])

    runtime = AgentRuntime(
        cfg,
        store=store,
        bus=EventBus(store),
        model_factory=factory,
        gpu_sampler=lambda: budget.GpuSample(util_pct=20.0, temp_c=45.0, measured=True),
        budget_path=budget_path,
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    started = runtime.start(RunRequest("build helper module", str(ws), route="auto"))
    assert started["run"]["budget"]["allowed"] is True
    assert seen_specs[-1]["provider"] == "openai"
    assert "free" in seen_specs[-1]["model"]

    # Private mode must NEVER fail over off-GPU to a hosted endpoint.
    ws_priv = tmp_path / "ws_priv"
    ws_priv.mkdir()
    priv = runtime.start(RunRequest("private check", str(ws_priv), route="private"))
    assert priv["run"]["status"] == "failed"
    assert "GPU minutes" in priv["run"]["reason"]
