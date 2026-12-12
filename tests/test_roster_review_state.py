"""The roster page counts a proved review state.

A helper that can edit files normally cannot review, but once it has a proved
review state (a proof for the CLI version installed now), routing hands it
reviews and the roster page must say the same.
"""
from __future__ import annotations

from typing import Any

import pytest

from faraday_ops import offload, offload_review, roster


def _cfg() -> dict[str, Any]:
    """One writer with a review block, one read-only reader."""
    return {
        "offload": {
            "enabled": True,
            "chain": ["writer", "reader"],
            "providers": [
                {
                    "name": "writer",
                    "mode": "batch",
                    "command": ["stub-writer", "{prompt}"],
                    "read_only": False,
                    "review": {"command": ["stub-writer", "{prompt}", "--plan"], "guard": "flags"},
                },
                {
                    "name": "reader",
                    "mode": "batch",
                    "command": ["stub-reader", "{prompt}"],
                    "read_only": True,
                },
            ],
        }
    }


@pytest.fixture
def home(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Point FARADAY_HOME at tmp_path so proofs land in the test's own folder."""
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "faraday-home"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "faraday-data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    # The suite sets FARADAY_NO_HELPER_PROBE=1, which makes cli_version return "".
    # Monkeypatch it to a fixed version so proofs can match.
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **k: "1.0")
    return tmp_path


def test_without_cfg_the_old_reason_stays() -> None:
    """No cfg means no proof check: the old reason is kept for existing callers."""
    cfg = _cfg()
    writer = offload.providers(cfg)["writer"]
    assert roster.can_review(writer) == (False, "can't review yet: it can edit files")
    assert roster.can_fill(writer, "review") == (False, "can't review yet: it can edit files")


def test_an_unproved_review_block_says_no_proved_review_state(home) -> None:
    """A review block with no proof says 'no proved review state'."""
    cfg = _cfg()
    writer = offload.providers(cfg)["writer"]
    ok, why = roster.can_review(writer, cfg=cfg)
    assert not ok
    assert "no proved review state" in why


def test_a_proof_for_the_current_version_makes_review_possible(home) -> None:
    """A proof for the CLI version installed now makes review possible."""
    cfg = _cfg()
    writer = offload.providers(cfg)["writer"]
    offload_review.save_proof("writer", version="1.0", ok=True)
    ok, why = roster.can_review(writer, cfg=cfg)
    assert ok
    # review_capable returns a reason string when capable; the roster page
    # treats any truthy reason as "can review", so the exact text is not
    # asserted here.  The grid cell test below checks the empty-reason path.


def test_a_proof_for_an_older_version_says_prove_again(home) -> None:
    """A proof for an older CLI version says 'prove again'."""
    cfg = _cfg()
    writer = offload.providers(cfg)["writer"]
    offload_review.save_proof("writer", version="0.9", ok=True)
    ok, why = roster.can_review(writer, cfg=cfg)
    assert not ok
    assert "prove again" in why


def test_the_grid_cell_for_a_proved_writer_has_no_cant_reason(home) -> None:
    """The grid cell for a proved writer is on with no reason."""
    cfg = _cfg()
    offload_review.save_proof("writer", version="1.0", ok=True)
    routing = {"order": [], "disabled": [], "roles": {"review": ["writer"]}}
    data = roster.grid(cfg, routing)
    review_row = next(row for row in data["roles"] if row["role"] == "review")
    cell = review_row["cells"]["writer"]
    assert cell["state"] == "on"
    assert cell["reason"] == ""