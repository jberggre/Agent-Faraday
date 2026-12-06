"""WO-9: the force-push deny rule must catch --force-with-lease, --mirror, --delete, --prune."""

from __future__ import annotations

import pytest

from faraday_ops import session as session_mod


# ---------------------------------------------------------------------------
# Raw-command path (denied_reason)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "git push --force-with-lease",
        "git push --mirror",
        "git push --delete",
        "git push --prune",
    ],
)
def test_raw_command_path_denies_new_spellings(command: str) -> None:
    decision = session_mod.denied_reason(command)
    assert decision is not None, command
    assert decision.rule == "deny:git push --force"


# ---------------------------------------------------------------------------
# Parsed-argv path (_argv_rule)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "argv",
    [
        ["git", "push", "--force-with-lease"],
        ["git", "push", "--mirror"],
        ["git", "push", "--delete"],
        ["git", "push", "--prune"],
    ],
)
def test_parsed_argv_path_denies_new_spellings(argv: list[str]) -> None:
    rule = session_mod._argv_rule(argv)
    assert rule == "git push --force"
