"""Code moved out of a frozen file stays frozen in the module it moved to."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import rails

ROOT = Path(__file__).resolve().parents[1]

# Modules made on 2026-12-10 by moving code byte for byte out of frozen files.
MOVED_OUT_OF_FROZEN = (
    "faraday_ops/control/server_get.py",
    "faraday_ops/workbench/runtime_approvals.py",
    "faraday_ops/workbench/runtime_budget.py",
    "faraday_ops/workbench/runtime_common.py",
    "faraday_ops/workbench/runtime_controls.py",
    "faraday_ops/workbench/runtime_tooling.py",
    "faraday_ops/workbench/tools_delegate.py",
    "faraday_ops/workbench/tools_git.py",
)

# Siblings of frozen files that were not made by moving frozen code. Whether they belong
# on the rail is the owner's decision; until then they are listed here so a new split is
# not mistaken for one of them.
KNOWN_UNFROZEN = frozenset(
    {
        "faraday_ops/desktop_probe.py",
        "faraday_ops/outbox_google.py",
        "faraday_ops/outbox_microsoft.py",
        "faraday_ops/outbox_smtp.py",
        "faraday_ops/session_extract.py",
        "faraday_ops/workbench/page_look_js.py",
        "faraday_ops/workbench/page_look_report.py",
    }
)


def _split_siblings() -> set[str]:
    siblings: set[str] = set()
    for frozen in rails.FROZEN_PATHS:
        if not frozen.endswith(".py"):
            continue
        stem = (ROOT / frozen).with_suffix("")
        for path in stem.parent.glob(f"{stem.name}_*.py"):
            siblings.add(path.relative_to(ROOT).as_posix())
    return siblings


@pytest.mark.parametrize("path", MOVED_OUT_OF_FROZEN)
def test_code_moved_out_of_a_frozen_file_is_still_frozen(path: str) -> None:
    assert (ROOT / path).is_file()
    assert rails.frozen_path(path) is True


def test_a_patch_to_moved_runtime_code_is_refused() -> None:
    path = "faraday_ops/workbench/runtime_tooling.py"
    patch = (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    )
    verdict = rails.evaluate(patch=patch, numstat=f"1\t1\t{path}", porcelain=f" M {path}")
    assert verdict.ok is False
    assert any(f"{path} is frozen" in reason for reason in verdict.reasons)


def test_a_future_split_of_offload_is_frozen_before_it_exists() -> None:
    assert rails.frozen_path("faraday_ops/offload_config.py") is True
    assert rails.frozen_path("faraday_ops/offloader.py") is False


def test_every_split_sibling_of_a_frozen_module_is_frozen_or_known() -> None:
    unfrozen = sorted(
        path
        for path in _split_siblings()
        if not rails.frozen_path(path) and path not in KNOWN_UNFROZEN
    )
    assert not unfrozen, (
        "these modules sit beside a frozen file but are not frozen; if code moved into them "
        f"from the frozen file, add them to rails.FROZEN_PATHS or FROZEN_PREFIXES: {unfrozen}"
    )


def test_the_known_unfrozen_list_has_no_stale_entries() -> None:
    stale = sorted(
        path for path in KNOWN_UNFROZEN if not (ROOT / path).is_file() or rails.frozen_path(path)
    )
    assert not stale, f"remove these from KNOWN_UNFROZEN: {stale}"
