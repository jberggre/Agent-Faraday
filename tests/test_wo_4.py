"""Test for wo_4 — branch_panel validation of source/target refs.

Defect: target_branch="-f" runs git checkout -f, which discards uncommitted
owner work.  source_branch="--abort" aborts an in-progress merge.

Fix: Apply the same _check_ref validation to source_branch and target_branch
in merge_into_main.
"""

import subprocess
import tempfile
from pathlib import Path
import pytest

from faraday_ops.workbench.branch_panel import merge_into_main, _check_ref


def _make_repo() -> Path:
    """Create a minimal git repo with one commit on main."""
    d = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-b", "main"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=d, check=True, capture_output=True)
    # Create an initial file and commit
    (d / "README.md").write_text("hello\n")
    subprocess.run(["git", "add", "README.md"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=d, check=True, capture_output=True)
    return d


# ── _check_ref unit tests ───────────────────────────────────────────────────

class TestCheckRef:
    def test_dash_prefix_rejected(self):
        with pytest.raises(ValueError, match="invalid ref"):
            _check_ref("-f")

    def test_double_dash_rejected(self):
        with pytest.raises(ValueError, match="invalid ref"):
            _check_ref("--abort")

    def test_valid_branch_accepted(self):
        assert _check_ref("feature/x") == "feature/x"

    def test_valid_tag_accepted(self):
        assert _check_ref("v1.0") == "v1.0"


# ── merge_into_main integration tests ───────────────────────────────────────

class TestMergeIntoMain:
    def test_target_branch_f_raises(self):
        """target_branch='-f' must raise ValueError, not run git checkout -f."""
        repo = _make_repo()
        with pytest.raises(ValueError, match="invalid ref"):
            merge_into_main(repo, source_branch="main", target_branch="-f")

    def test_source_branch_abort_raises(self):
        """source_branch='--abort' must raise ValueError."""
        repo = _make_repo()
        with pytest.raises(ValueError, match="invalid ref"):
            merge_into_main(repo, source_branch="--abort", target_branch="main")

    def test_dirty_tracked_file_still_dirty_after_f_attempt(self):
        """Even though -f is rejected, a dirty tracked file must remain dirty."""
        repo = _make_repo()
        # Make a tracked file dirty
        (repo / "README.md").write_text("dirty\n")
        with pytest.raises(ValueError, match="invalid ref"):
            merge_into_main(repo, source_branch="main", target_branch="-f")
        # The file should still be dirty
        assert (repo / "README.md").read_text().strip() == "dirty"
