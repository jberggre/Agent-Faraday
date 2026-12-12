"""The release history: what was published, when, from which commit."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from faraday_ops import releases
from faraday_ops.releases import ReleaseError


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


def test_new_id_is_utc_time_and_short_digest() -> None:
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    release_id = releases.new_id("abcdef1234567", now=fixed)
    assert release_id == "20260102T030405Z-abcdef1"
    with pytest.raises(ReleaseError):
        releases.new_id("abc123")


def test_record_then_get_round_trip(tmp_path: Path) -> None:
    record = releases.record(
        "myapp",
        release_id="20260102T030405Z-abcdef1",
        environment="production",
        target="https://example.com",
        commit="abcdef1234567",
        branch="main",
        subject="first commit",
        files_digest="abcdef1234567",
        url="https://example.com",
        home=tmp_path,
    )
    assert record["id"] == "20260102T030405Z-abcdef1"
    assert record["app"] == "myapp"
    assert record["environment"] == "production"
    assert record["status"] == "live"
    assert record["created_at"].endswith("+00:00")

    fetched = releases.get("myapp", "20260102T030405Z-abcdef1", home=tmp_path)
    assert fetched == record


def test_record_refuses_an_existing_id(tmp_path: Path) -> None:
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
    with pytest.raises(ReleaseError, match="already exists"):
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


def test_bad_app_or_id_is_refused_before_any_file(tmp_path: Path) -> None:
    for bad_app in ("../x", "A B", "x/y"):
        with pytest.raises(ReleaseError):
            releases.record(
                bad_app,
                release_id="20260102T030405Z-abcdef1",
                environment="production",
                target="https://example.com",
                commit="abcdef1",
                branch="main",
                subject="first commit",
                files_digest="abcdef1",
                home=tmp_path,
            )
    assert list(tmp_path.iterdir()) == []


def test_set_status_appends_and_never_rewrites_the_record(tmp_path: Path) -> None:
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
    record_path = tmp_path / "releases" / "myapp" / "records" / "20260102T030405Z-abcdef1.json"
    original_bytes = record_path.read_bytes()

    releases.set_status("myapp", "20260102T030405Z-abcdef1", "rolled_back", note="oops", home=tmp_path)

    assert record_path.read_bytes() == original_bytes
    events_path = tmp_path / "releases" / "myapp" / "events.jsonl"
    lines = events_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    last_event = json.loads(lines[-1])
    assert last_event["status"] == "rolled_back"
    assert last_event["note"] == "oops"


def test_list_is_newest_first_with_current_status(tmp_path: Path) -> None:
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
        home=tmp_path,
    )
    releases.set_status("myapp", "20260102T030405Z-abcdef1", "rolled_back", home=tmp_path)

    listed = releases.list_releases("myapp", home=tmp_path)
    assert len(listed) == 2
    assert listed[0]["id"] == "20260103T030405Z-abcdef2"
    assert listed[1]["id"] == "20260102T030405Z-abcdef1"
    assert listed[1]["status"] == "rolled_back"


def test_history_marks_released_commits(tmp_path: Path) -> None:
    repo = _repo_with_two_commits(tmp_path)
    commits = _git(repo, "log", "--format=%H").splitlines()
    first_commit = commits[1]  # second commit is first in log
    second_commit = commits[0]  # first commit is last in log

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

    # The second commit has no releases
    releases.record(
        "myapp",
        release_id="20260103T000000Z-bcd1234",
        environment="preview",
        target="https://preview.example.com",
        commit=first_commit,
        branch="main",
        subject="second commit",
        files_digest=first_commit,
        home=tmp_path,
    )

    history = releases.history("myapp", repo, home=tmp_path)
    assert len(history) == 2
    assert history[0]["commit"] == second_commit
    assert len(history[0]["releases"]) == 1
    assert history[0]["releases"][0]["id"].endswith("-abcdef1")
    assert history[1]["commit"] == first_commit
    assert len(history[1]["releases"]) == 1
    assert history[1]["releases"][0]["id"].endswith("-bcd1234")


def test_history_of_a_folder_that_is_not_a_repo_is_empty(tmp_path: Path) -> None:
    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()
    history = releases.history("myapp", not_a_repo, home=tmp_path)
    assert history == []


def test_rollback_options_skip_the_live_one_and_failed_ones(tmp_path: Path) -> None:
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
        home=tmp_path,
    )
    releases.record(
        "myapp",
        release_id="20260104T030405Z-abcdef3",
        environment="production",
        target="https://example.com",
        commit="abcdef3",
        branch="main",
        subject="third commit",
        files_digest="abcdef3",
        status="failed",
        home=tmp_path,
    )
    releases.set_status("myapp", "20260103T030405Z-abcdef2", "rolled_back", home=tmp_path)

    options = releases.rollback_options("myapp", "production", home=tmp_path)
    assert len(options) == 2
    assert options[0]["id"] == "20260103T030405Z-abcdef2"
    assert options[1]["id"] == "20260102T030405Z-abcdef1"


def test_rollback_options_say_code_only_or_code_and_data(tmp_path: Path) -> None:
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

    options = releases.rollback_options("myapp", "production", home=tmp_path)
    assert len(options) == 1
    assert options[0]["id"] == "20260102T030405Z-abcdef1"
    assert options[0]["brings_back"] == "code only"


def test_rollback_options_keep_at_most_ten(tmp_path: Path) -> None:
    for i in range(12):
        releases.record(
            "myapp",
            release_id=f"202601{i:02d}T030405Z-abcdef{i}",
            environment="production",
            target="https://example.com",
            commit=f"abcdef{i}",
            branch="main",
            subject=f"commit {i}",
            files_digest=f"abcdef{i}",
            home=tmp_path,
        )
    releases.set_status("myapp", "20260100T030405Z-abcdef0", "rolled_back", home=tmp_path)

    options = releases.rollback_options("myapp", "production", home=tmp_path)
    assert len(options) == 10