"""Tests for router.plan(review_only=...) and its only_read_only alias (R4)."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import offload_review, router


@pytest.fixture(autouse=True)
def _iso(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    offload_review.clear_version_cache()


def _cfg() -> dict:
    return {
        "offload": {
            "enabled": True,
            "chain": ["ro", "proved", "unproved"],
            "providers": [
                {
                    "name": "ro",
                    "mode": "batch",
                    "family": "fam-ro",
                    "command": ["ro-cli", "{prompt}"],
                    "read_only": True,
                },
                {
                    "name": "proved",
                    "mode": "batch",
                    "family": "fam-proved",
                    "command": ["proved-cli", "{prompt}"],
                    "read_only": False,
                    "review": {"command": ["proved-cli", "{prompt}", "--plan"], "guard": "flags"},
                },
                {
                    "name": "unproved",
                    "mode": "batch",
                    "family": "fam-unproved",
                    "command": ["unproved-cli", "{prompt}"],
                    "read_only": False,
                    "review": {"command": ["unproved-cli", "{prompt}", "--plan"], "guard": "flags"},
                },
            ],
        }
    }


def test_review_only_keeps_proved_and_read_only_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "3.1")
    offload_review.save_proof("proved", version="3.1", ok=True)
    plan = router.plan(_cfg(), review_only=True)
    assert "ro" in plan["order"]
    assert "proved" in plan["order"]
    assert "unproved" not in plan["order"]
    skips = {s["name"]: s["reason"] for s in plan["skipped"]}
    assert skips["unproved"].startswith("no proved review state")


def test_only_read_only_alias_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "3.1")
    offload_review.save_proof("proved", version="3.1", ok=True)
    plan = router.plan(_cfg(), only_read_only=True)
    assert "ro" in plan["order"]
    assert "proved" in plan["order"]
    assert "unproved" not in plan["order"]


def test_review_only_false_keeps_todays_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "3.1")
    plan = router.plan(_cfg(), review_only=False)
    assert "ro" not in plan["order"]
    assert "proved" in plan["order"]
    assert "unproved" in plan["order"]
