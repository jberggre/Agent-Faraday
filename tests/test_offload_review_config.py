"""A provider can declare a review state: the argv, the guard and an optional timeout."""
from __future__ import annotations

from tests.conftest import repo_config_file

from pathlib import Path

import pytest
import yaml

from faraday_ops.offload_config import GUARDS, OffloadError, ReviewState, providers

ROOT = Path(__file__).resolve().parents[1]


def cfg_with_review(review, **extra) -> dict:
    spec = {"name": "fake", "mode": "batch", "command": ["fake", "-p", "{prompt}"]}
    if review is not None:
        spec["review"] = review
    spec.update(extra)
    return {"offload": {"enabled": True, "providers": [spec]}}


def test_review_block_parses() -> None:
    cfg = cfg_with_review(
        {
            "command": ["claude", "-p", "{prompt}", "--permission-mode", "plan"],
            "guard": "flags",
            "timeout_s": 600,
        }
    )
    parsed = providers(cfg)["fake"]
    assert parsed.review is not None
    assert parsed.review.command == ("claude", "-p", "{prompt}", "--permission-mode", "plan")
    assert parsed.review.guard == "flags"
    assert parsed.review.timeout_s == 600.0


def test_review_timeout_is_optional() -> None:
    cfg = cfg_with_review({"command": ["claude", "-p", "{prompt}"], "guard": "flags"})
    parsed = providers(cfg)["fake"]
    assert parsed.review is not None
    assert parsed.review.timeout_s is None


def test_provider_without_review_has_none() -> None:
    parsed = providers(cfg_with_review(None))["fake"]
    assert parsed.review is None


def test_unknown_guard_is_refused() -> None:
    cfg = cfg_with_review({"command": ["claude", "-p", "{prompt}"], "guard": "magic"})
    with pytest.raises(OffloadError, match="review guard must be one of flags, copy"):
        providers(cfg)


def test_review_command_without_prompt_token_is_refused() -> None:
    cfg = cfg_with_review({"command": ["claude", "--permission-mode", "plan"], "guard": "flags"})
    with pytest.raises(OffloadError, match="must contain"):
        providers(cfg)


def test_empty_review_command_is_refused() -> None:
    cfg = cfg_with_review({"command": [], "guard": "flags"})
    with pytest.raises(OffloadError, match="review command is empty"):
        providers(cfg)


def test_review_that_is_not_a_mapping_is_refused() -> None:
    cfg = cfg_with_review("flags")
    with pytest.raises(OffloadError, match="review must be a mapping"):
        providers(cfg)


def test_guards_constant() -> None:
    assert GUARDS == ("flags", "copy")


def test_review_state_is_frozen() -> None:
    state = ReviewState(command=("claude", "{prompt}"), guard="flags")
    with pytest.raises(Exception):
        state.guard = "copy"  # type: ignore[misc]


def test_shipped_config_still_parses() -> None:
    cfg = yaml.safe_load(repo_config_file(ROOT).read_text(encoding="utf-8"))
    parsed = providers(cfg)
    assert parsed, "the shipped config must still declare providers"