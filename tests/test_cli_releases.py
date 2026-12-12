"""`faraday releases`: the release history, one line per release."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from faraday_ops import cli, releases


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _repo_with_two_commits(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "first commit")
    (repo / "b.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "second commit")
    return repo


def test_list_with_no_releases_says_so(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    code = cli.main(["releases", "list", "myapp"])
    captured = capsys.readouterr()
    assert code == 0
    assert "no releases for myapp yet" in captured.out


def test_list_and_show_print_the_release(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    releases.record(
        "myapp",
        release_id="20260102T030405Z-abcdef1",
        environment="production",
        target="https://example.com",
        commit="abcdef1234567",
        branch="main",
        subject="first commit",
        files_digest="abcdef1234567",
        home=tmp_path,
    )
    code = cli.main(["releases", "list", "myapp"])
    captured = capsys.readouterr()
    assert code == 0
    assert "20260102T030405Z-abcdef1" in captured.out
    assert "production" in captured.out
    assert "live" in captured.out
    assert "abcdef1" in captured.out
    assert "first commit" in captured.out

    code = cli.main(["releases", "show", "myapp", "20260102T030405Z-abcdef1"])
    captured = capsys.readouterr()
    assert code == 0
    assert "20260102T030405Z-abcdef1" in captured.out


def test_history_prints_release_marks(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    repo = _repo_with_two_commits(tmp_path)
    commits = _git(repo, "log", "--format=%H").splitlines()
    second_commit = commits[0]

    releases.record(
        "myapp",
        release_id="20260102T000000Z-abcdef1",
        environment="production",
        target="https://example.com",
        commit=second_commit,
        branch="main",
        subject="first commit",
        files_digest=second_commit,
        home=tmp_path,
    )
    code = cli.main(["releases", "history", "myapp", "--repo", str(repo)])
    captured = capsys.readouterr()
    assert code == 0
    assert "first commit" in captured.out
    assert "[production live" in captured.out


def test_rollback_options_json(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    releases.record(
        "myapp",
        release_id="20260102T030405Z-abcdef1",
        environment="production",
        target="https://example.com",
        commit="abcdef1",
        branch="main",
        subject="first commit",
        files_digest="abcdef1",
        home=tmp_path,
    )
    releases.record(
        "myapp",
        release_id="20260103T030405Z-abcdef2",
        environment="production",
        target="https://example.com",
        commit="abcdef2",
        branch="main",
        subject="second commit",
        files_digest="abcdef2",
        data_snapshot="snapshot-123",
        home=tmp_path,
    )
    releases.set_status("myapp", "20260102T030405Z-abcdef1", "rolled_back", home=tmp_path)

    code = cli.main(["releases", "rollback-options", "myapp", "--json"])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert len(payload) == 1
    assert payload[0]["id"] == "20260102T030405Z-abcdef1"
    assert payload[0]["brings_back"] == "code only"


def test_bad_app_name_is_an_error_with_exit_1(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    code = cli.main(["releases", "list", "../x"])
    captured = capsys.readouterr()
    assert code == 1
    assert "error:" in captured.err