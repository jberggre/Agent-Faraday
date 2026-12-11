"""The three mail transports beside outbox.py are frozen: mail leaves the machine through them."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import rails

ROOT = Path(__file__).resolve().parents[1]

TRANSPORTS = (
    "faraday_ops/outbox_google.py",
    "faraday_ops/outbox_microsoft.py",
    "faraday_ops/outbox_smtp.py",
)


@pytest.mark.parametrize("path", TRANSPORTS)
def test_each_mail_transport_is_frozen(path: str) -> None:
    assert (ROOT / path).is_file()
    assert rails.frozen_path(path) is True
    assert rails.frozen_path("./" + path) is True


def test_a_patch_to_the_smtp_transport_is_refused() -> None:
    path = "faraday_ops/outbox_smtp.py"
    patch = (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    )
    verdict = rails.evaluate(patch=patch, numstat=f"1\t1\t{path}", porcelain=f" M {path}")
    assert verdict.ok is False
    assert any(f"{path} is frozen" in reason for reason in verdict.reasons)


def test_a_new_outbox_module_is_not_frozen_by_accident() -> None:
    assert rails.frozen_path("faraday_ops/outbox_report.py") is False
