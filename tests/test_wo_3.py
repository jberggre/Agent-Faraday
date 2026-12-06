"""WO-3 tests: branch_panel._check_ref rejects option-like refs; push_branch validates."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from faraday_ops.workbench import branch_panel


# ---------------------------------------------------------------------------
# _check_ref unit tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value",
    [
        "main",
        "feature/foo",
        "release-1.0",
        "v2.3.4",
        "a.b-c_d/e",
        "origin",
        "",  # empty is allowed (used as default branch)
    ],
)
def test_check_ref_accepts_valid(value: str):
    """Valid refs must pass through unchanged."""
    result = branch_panel._check_ref(value)
    assert result == value


@pytest.mark.parametrize(
    "value",
    [
        "--force",
        "--mirror",
        "--delete",
        "-u",
        "-f",
        "foo --bar",
        "branch;rm -rf /",
        "branch`whoami`",
        "$HOME/evil",
        "\x00bad",
    ],
)
def test_check_ref_rejects_invalid(value: str):
    """Refs that start with '-' or contain disallowed chars must raise."""
    with pytest.raises(ValueError, match="invalid ref"):
        branch_panel._check_ref(value)


# ---------------------------------------------------------------------------
# push_branch integration tests (mock gitsafe to avoid real git)
# ---------------------------------------------------------------------------

@pytest.fixture()
def _mock_git():
    """Patch gitsafe.run_git so no real git is invoked."""
    with patch("faraday_ops.workbench.branch_panel.gitsafe.run_git") as mock:
        mock.return_value = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        yield mock


def test_push_branch_accepts_valid_refs(_mock_git):
    """Normal remote/branch names should pass validation and call git."""
    result = branch_panel.push_branch(
        Path("/tmp/repo"),
        remote="origin",
        branch="feature/test",
        confirmed=True,
    )
    assert result == {"ok": True, "pushed": True}
    _mock_git.assert_called_once_with(
        Path("/tmp/repo"), "push", "origin", "feature/test", write=True
    )


def test_push_branch_rejects_dash_remote(_mock_git):
    """A remote starting with '-' must raise before git is called."""
    with pytest.raises(ValueError, match="invalid ref"):
        branch_panel.push_branch(
            Path("/tmp/repo"),
            remote="--evil",
            branch="main",
            confirmed=True,
        )
    _mock_git.assert_not_called()


def test_push_branch_rejects_dash_branch(_mock_git):
    """A branch starting with '-' must raise before git is called."""
    with pytest.raises(ValueError, match="invalid ref"):
        branch_panel.push_branch(
            Path("/tmp/repo"),
            remote="origin",
            branch="--force",
            confirmed=True,
        )
    _mock_git.assert_not_called()


def test_push_branch_rejects_mirror(_mock_git):
    """The '--mirror' attack vector must be blocked."""
    with pytest.raises(ValueError, match="invalid ref"):
        branch_panel.push_branch(
            Path("/tmp/repo"),
            remote="origin",
            branch="--mirror",
            confirmed=True,
        )
    _mock_git.assert_not_called()


def test_push_branch_rejects_delete(_mock_git):
    """The '--delete' attack vector must be blocked."""
    with pytest.raises(ValueError, match="invalid ref"):
        branch_panel.push_branch(
            Path("/tmp/repo"),
            remote="origin",
            branch="--delete",
            confirmed=True,
        )
    _mock_git.assert_not_called()


def test_push_branch_rejects_special_chars(_mock_git):
    """Refs with semicolons, backticks, dollar signs must be rejected."""
    for bad in ["foo;bar", "branch`cmd`", "$HOME/evil"]:
        with pytest.raises(ValueError, match="invalid ref"):
            branch_panel.push_branch(
                Path("/tmp/repo"),
                remote="origin",
                branch=bad,
                confirmed=True,
            )
    _mock_git.assert_not_called()


def test_push_branch_force_flag_still_refused():
    """The existing force=True guard must still raise."""
    with pytest.raises(ValueError, match="Force-push is never allowed"):
        branch_panel.push_branch(
            Path("/tmp/repo"),
            remote="origin",
            branch="main",
            confirmed=True,
            force=True,
        )


def test_push_branch_no_confirmation_refused():
    """confirmed=False must raise before any validation."""
    with pytest.raises(ValueError, match="Push requires explicit owner confirmation"):
        branch_panel.push_branch(
            Path("/tmp/repo"),
            remote="--evil",
            branch="--force",
            confirmed=False,
        )
