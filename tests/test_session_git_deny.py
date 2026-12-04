"""The deny list is immutable even in yolo mode; git's global options must not hide a forced push."""

from __future__ import annotations

import pytest

from faraday_ops import session as session_mod


@pytest.mark.parametrize(
    "command",
    [
        "git push --force",
        "git push -f origin main",
        "git push origin +main",
        "git -C . push --force",
        "git -C /tmp/some/repo push -f",
        "git -c user.name=x push --force",
        "git -c core.pager=cat -C . push origin +main",
        "git --git-dir=.git push --force",
        "git --git-dir .git --work-tree . push -f",
        "git --no-pager -C . push --force",
        "bash -c 'git -C . push --force'",
    ],
)
def test_a_forced_push_is_refused_however_git_is_invoked(command: str) -> None:
    decision = session_mod.denied_reason(command)
    assert decision is not None, command
    assert decision.rule == "deny:git push --force"


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git -C . push origin main",
        "git -c user.name=x push",
        "git --git-dir=.git status",
        "git -C . status",
        "git log --oneline",
        "git commit -m 'never push --force'",
        "git -C pushy-dir status",
    ],
)
def test_ordinary_git_commands_are_not_refused(command: str) -> None:
    assert session_mod.denied_reason(command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        'bash -ec "rm -rf /"',
        'sh -lc "rm -rf /"',
        'bash -e -c "rm -rf /"',
    ],
)
def test_combined_short_shell_flags_with_c_are_inspected(command: str) -> None:
    decision = session_mod.denied_reason(command)
    assert decision is not None, command
    assert decision.rule == "deny:rm -rf /"


def test_shell_c_after_double_dash_is_not_treated_as_inline_command() -> None:
    assert session_mod.denied_reason('bash -- -c "rm -rf /"') is None
