import subprocess
import pytest
from faraday_ops.workbench import gitsafe


def _repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return str(path)


class TestRunGit:
    def test_returns_stdout_and_code(self, tmp_path):
        repo = _repo(tmp_path)
        result = gitsafe.run_git(repo, "rev-parse", "--is-inside-work-tree")
        assert result.returncode == 0
        assert result.stdout.strip() == "true"

    def test_failure_is_returned_not_raised(self, tmp_path):
        repo = _repo(tmp_path)
        result = gitsafe.run_git(repo, "no-such-subcommand")
        assert result.returncode != 0

    def test_check_raises(self, tmp_path):
        repo = _repo(tmp_path)
        with pytest.raises(subprocess.CalledProcessError):
            gitsafe.run_git(repo, "no-such-subcommand", check=True)

    def test_timeout_is_passed_on(self, tmp_path, monkeypatch):
        repo = _repo(tmp_path)
        recorded = []

        def fake_run(argv, env=None, timeout=None):
            recorded.append((argv, env, timeout))
            return subprocess.CompletedProcess(argv, 0, "")

        monkeypatch.setattr(gitsafe, "_run", fake_run)
        gitsafe.run_git(repo, "status", timeout=7)
        argv, _, to = recorded[-1]
        assert to == 7
        assert "-C" in argv
        assert repo in argv
        assert argv[-1] == "status"

    def test_a_repo_cannot_name_a_program(self, tmp_path):
        repo = _repo(tmp_path)
        hook = tmp_path / "hook.sh"
        hook.write_text("#!/bin/sh\ntouch {}/ran\n".format(tmp_path))
        hook.chmod(0o755)
        subprocess.run(
            ["git", "config", "core.fsmonitor", str(hook)],
            cwd=repo, check=True,
        )
        result = gitsafe.run_git(repo, "status")
        assert result.returncode == 0
        ran = tmp_path / "ran"
        assert not ran.exists()
