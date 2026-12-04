"""Dashboard -> System: Refresh re-probes for real, and a warning with a known fix can be fixed."""
from __future__ import annotations

import json

from faraday_ops import offload
from faraday_ops.workbench import system_checks

OLD_LIST = "Fetching available models...\ngemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
NEW_LIST = (
    "Fetching available models...\n"
    "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
    "claude-sonnet-5-5-low\tClaude Sonnet 5.5 (Low)\n"
    "claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)\n"
    "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
)
BLOCK = "this account's Antigravity no longer lists its model (agy models, 2026-11-30)"


def cfg(model="claude-sonnet-4-6", reason=BLOCK):
    return {
        "offload": {
            "enabled": True,
            "chain": ["antigravity-sonnet"],
            "providers": [
                {
                    "name": "antigravity-sonnet",
                    "mode": "batch",
                    "blocked_reason": reason,
                    "command": ["agy", "-p", "{prompt}", "--model", model, "--mode", "accept-edits"],
                },
                {"name": "plain", "mode": "batch", "command": ["echo", "{prompt}"]},
            ],
        },
        "models": {"local_ollama_host": "http://127.0.0.1:1"},
    }


class Runner:
    """Stands in for running `agy models`; counts every call."""

    def __init__(self, text):
        self.text = text
        self.calls = 0

    def __call__(self, argv, timeout=20):
        self.calls += 1
        assert argv == ["agy", "models"]
        return 0, self.text


def by_id(report, check_id):
    return next(row for row in report["checks"] if row["id"] == check_id)


def test_parse_agy_models_skips_the_header_and_reads_ids():
    assert system_checks.parse_agy_models(NEW_LIST) == [
        "gemini-4-hydrogen-high",
        "claude-sonnet-5-5-low",
        "claude-sonnet-5-5-medium",
        "claude-sonnet-5-5-high",
    ]


def test_refresh_runs_the_probe_every_time_and_never_serves_a_cached_answer():
    runner = Runner(OLD_LIST)
    first = system_checks.refresh(cfg(), runner=runner, fetch=lambda url: None)
    assert runner.calls == 1
    assert "claude-sonnet-5-5-medium" not in first["probes"]["agy"]["models"]
    runner.text = NEW_LIST  # the owner upgraded
    second = system_checks.refresh(cfg(), runner=runner, fetch=lambda url: None)
    assert runner.calls == 2
    assert "claude-sonnet-5-5-medium" in second["probes"]["agy"]["models"]


def test_a_model_that_is_listed_again_makes_the_block_stale_and_offers_to_lift_it():
    runner = Runner("Fetching...\nclaude-sonnet-4-6\tSonnet\n")
    report = system_checks.refresh(cfg(), runner=runner, fetch=lambda url: None)
    row = by_id(report, "helper-model:antigravity-sonnet")
    assert row["state"] == "warn"
    assert row["fix"]["kind"] == "unblock"
    assert "lists claude-sonnet-4-6" in row["detail"]


def test_a_newer_model_of_the_same_kind_is_offered_as_the_replacement():
    report = system_checks.refresh(cfg(), runner=Runner(NEW_LIST), fetch=lambda url: None)
    row = by_id(report, "helper-model:antigravity-sonnet")
    assert row["fix"]["kind"] == "repoint"
    assert row["fix"]["model"] == "claude-sonnet-5-5-medium"
    assert "claude-sonnet-4-6" in row["fix"]["summary"] and "claude-sonnet-5-5-medium" in row["fix"]["summary"]


def test_no_listed_model_of_the_kind_means_how_to_fix_text_and_no_button():
    report = system_checks.refresh(cfg(model="gpt-oss-120b"), runner=Runner(NEW_LIST), fetch=lambda url: None)
    row = by_id(report, "helper-model:antigravity-sonnet")
    assert row["fix"] is None
    assert row["how_to"]


def test_a_failed_probe_is_reported_and_has_no_fix():
    class Broken:
        def __call__(self, argv, timeout=20):
            raise FileNotFoundError("agy")

    report = system_checks.refresh(cfg(), runner=Broken(), fetch=lambda url: None)
    assert report["probes"]["agy"]["ok"] is False
    row = by_id(report, "helper-model:antigravity-sonnet")
    assert row["fix"] is None and row["how_to"]


def test_fix_plan_says_what_will_happen_and_changes_nothing():
    runner = Runner(NEW_LIST)
    config = cfg()
    plan = system_checks.fix_plan(config, "helper-model:antigravity-sonnet", runner=runner, fetch=lambda url: None)
    assert plan["confirm_required"] is True
    assert plan["steps"] and "claude-sonnet-5-5-medium" in " ".join(plan["steps"])
    assert offload.providers(config)["antigravity-sonnet"].blocked_reason  # still blocked


def test_apply_without_confirmation_does_nothing():
    runner = Runner(NEW_LIST)
    config = cfg()
    result = system_checks.apply_fix(config, "helper-model:antigravity-sonnet", confirmed=False, runner=runner, fetch=lambda url: None)
    assert result["ok"] is False
    assert offload.providers(config)["antigravity-sonnet"].blocked_reason


def test_apply_runs_the_fix_then_rechecks_and_the_warning_is_gone():
    runner = Runner(NEW_LIST)
    config = cfg()
    result = system_checks.apply_fix(config, "helper-model:antigravity-sonnet", confirmed=True, runner=runner, fetch=lambda url: None)
    assert result["ok"] is True
    provider = offload.providers(config)["antigravity-sonnet"]
    assert provider.blocked_reason == ""
    assert provider.command[provider.command.index("--model") + 1] == "claude-sonnet-5-5-medium"
    assert result["check"]["state"] == "ok"
    assert result["check"]["fix"] is None
    assert result["rechecked"] is True
    # and it can be put back
    system_checks.undo_fix(config, "antigravity-sonnet")
    assert offload.providers(config)["antigravity-sonnet"].blocked_reason


def test_apply_refuses_a_fix_the_live_probe_no_longer_supports():
    config = cfg()
    result = system_checks.apply_fix(config, "helper-model:antigravity-sonnet", confirmed=True, runner=Runner(OLD_LIST), fetch=lambda url: None)
    assert result["ok"] is False
    assert offload.providers(config)["antigravity-sonnet"].blocked_reason


def test_an_unknown_check_id_has_no_fix():
    result = system_checks.apply_fix(cfg(), "nothing-like-this", confirmed=True, runner=Runner(NEW_LIST), fetch=lambda url: None)
    assert result["ok"] is False


def test_the_probe_cache_file_is_written_under_the_harness_home_only(tmp_path):
    system_checks.refresh(cfg(), runner=Runner(NEW_LIST), fetch=lambda url: None)
    from faraday_ops import paths

    assert json.loads(paths.state_file("system_probe.json").read_text())["probes"]["agy"]["ok"] is True


def test_the_system_routes_are_writes_so_a_page_load_cannot_run_them():
    from faraday_ops.control.server import READ_ROUTES, WRITE_ROUTES

    for route in ("/v1/workbench/system/refresh", "/v1/workbench/system/fix-plan", "/v1/workbench/system/fix"):
        assert route in WRITE_ROUTES
        assert route not in READ_ROUTES
