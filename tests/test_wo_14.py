"""WO-14 — Independent verifier invents model tags and loopback prefix check.

Defect 1: With fewer than two local models, choose_independent_local_model
falls back to non-existent tags (gemma4:12b, qwen3.6:35b-a3b), so the
verifier fails and every outward action is blocked with an unactionable reason.

Fix: Return a typed refusal naming the configuration fix
("needs a second local model; set models.roster").

Defect 2: The loopback guard uses str.startswith, so
http://127.0.0.1.attacker.example passes.

Fix: Parse with urllib.parse and compare hostname against {"127.0.0.1", "localhost", "::1"}.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.safety.action_check import (
    ActionCheckResult,
    IndependentModelRefused,
    choose_independent_local_model,
    check_outward_action,
)


# --------------------------------------------------------------------------- helpers

def _two_model_cfg(tmp_path: Path) -> dict:
    """Config with two distinct local models."""
    return {
        "data_dir": str(tmp_path),
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "gemma4:12b"},
                "architect": {"model": "deepseek-r1:14b"},
            },
        },
    }


def _single_model_cfg(tmp_path: Path) -> dict:
    """Config with only one local model — triggers the defect."""
    return {
        "data_dir": str(tmp_path),
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "gemma4:12b"},
            },
        },
    }


def _no_model_cfg(tmp_path: Path) -> dict:
    """Config with zero local models."""
    return {
        "data_dir": str(tmp_path),
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "claude-opus"},
            },
        },
    }


# --------------------------------------------------------------------------- Defect 1: no second model → ok: False with reason

class TestNoSecondModel:
    """When fewer than two local models exist, check_outward_action must
    return ok:False with a typed refusal, not raise an exception."""

    def test_single_local_model_returns_refusal_not_exception(self, tmp_path: Path):
        cfg = _single_model_cfg(tmp_path)
        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
        )
        assert isinstance(res, ActionCheckResult)
        assert res.blocked is True
        assert res.passed_check is False
        assert res.stage == "d3_no_independent_model"
        assert "needs a second local model" in res.reason.lower()

    def test_zero_local_models_returns_refusal_not_exception(self, tmp_path: Path):
        cfg = _no_model_cfg(tmp_path)
        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="claude-opus",
        )
        assert isinstance(res, ActionCheckResult)
        assert res.blocked is True
        assert res.stage == "d3_no_independent_model"

    def test_choose_independent_local_model_raises_typed_exception(self, tmp_path: Path):
        cfg = _single_model_cfg(tmp_path)
        with pytest.raises(IndependentModelRefused, match="needs a second local model"):
            choose_independent_local_model("gemma4:12b", cfg)


# --------------------------------------------------------------------------- Defect 2: loopback prefix check

class TestLoopbackHostnameCheck:
    """The verifier must reject any host whose hostname does not exactly
    match 127.0.0.1, localhost, or ::1."""

    def test_127_dot_0_dot_0_1_is_allowed(self, tmp_path: Path):
        cfg = _two_model_cfg(tmp_path)
        cfg["models"]["local_ollama_host"] = "http://127.0.0.1:11434"

        def _fake_verifier(model: str, prompt: str) -> str:
            return '{"match": true, "reason": "ok"}'

        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
            verifier_call=_fake_verifier,
        )
        assert res.blocked is False

    def test_localhost_is_allowed(self, tmp_path: Path):
        cfg = _two_model_cfg(tmp_path)
        cfg["models"]["local_ollama_host"] = "http://localhost:11434"

        def _fake_verifier(model: str, prompt: str) -> str:
            return '{"match": true, "reason": "ok"}'

        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
            verifier_call=_fake_verifier,
        )
        assert res.blocked is False

    def test_ipv6_loopback_is_allowed(self, tmp_path: Path):
        cfg = _two_model_cfg(tmp_path)
        cfg["models"]["local_ollama_host"] = "http://[::1]:11434"

        def _fake_verifier(model: str, prompt: str) -> str:
            return '{"match": true, "reason": "ok"}'

        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
            verifier_call=_fake_verifier,
        )
        assert res.blocked is False

    def test_127_dot_0_dot_0_1_attacker_example_is_refused(self, tmp_path: Path):
        """A hostname that only *starts with* 127.0.0.1 must be refused."""
        cfg = _two_model_cfg(tmp_path)
        cfg["models"]["local_ollama_host"] = "http://127.0.0.1.attacker.example:11434"

        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
        )
        assert isinstance(res, ActionCheckResult)
        assert res.blocked is True
        # The ValueError from hostname check is caught by the generic except
        # and wrapped as a verifier error — still blocked.
        assert "loopback" in res.reason.lower() or "no model" in res.reason.lower()

    def test_random_external_host_is_refused(self, tmp_path: Path):
        cfg = _two_model_cfg(tmp_path)
        cfg["models"]["local_ollama_host"] = "http://192.168.1.50:11434"

        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
        )
        assert isinstance(res, ActionCheckResult)
        assert res.blocked is True
        assert res.stage == "d3_verifier_error"

    def test_localhost_with_subdomain_is_refused(self, tmp_path: Path):
        """localhost.localdomain or dev.localhost must be refused."""
        cfg = _two_model_cfg(tmp_path)
        cfg["models"]["local_ollama_host"] = "http://localhost.evil.example:11434"

        res = check_outward_action(
            {"action_kind": "send", "recipients": ["a@example.com"], "content": "Hello"},
            original_request="Send hello",
            cfg=cfg,
            primary_model="gemma4:12b",
        )
        assert isinstance(res, ActionCheckResult)
        assert res.blocked is True
        assert res.stage == "d3_verifier_error"
