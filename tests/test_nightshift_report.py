"""The morning handoff: finished branches to approve, blockers sorted by who can clear them."""

from __future__ import annotations

import subprocess
from pathlib import Path

from faraday_ops import nightshift_report as report


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True,
    )


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def test_branches_ahead_of_main_are_listed_with_their_commits(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "night/fix-x")
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "Fix x")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "idle")  # no commits ahead: not finished work
    items = report.finished_branches(repo)
    assert [b.name for b in items] == ["night/fix-x"]
    assert items[0].subjects == ["Fix x"] and items[0].files == 1


def test_a_repo_with_no_main_reports_nothing(tmp_path):
    assert report.finished_branches(tmp_path / "nowhere") == []


def test_owner_only_blockers_are_split_from_retryable_ones():
    items = [
        {"kind": "price", "title": "Price item:dish", "detail": "A price is the owner's call."},
        {"kind": "blocker", "title": "step D2", "detail": "owner must allow Copilot for this folder"},
        {"kind": "blocker", "title": "step B1", "detail": "no evidence file campaign/evidence/B1-*.txt"},
    ]
    owner, retry = report.classify(items)
    assert [i["title"] for i in owner] == ["Price item:dish", "step D2"]
    assert [i["title"] for i in retry] == ["step B1"]


def test_render_names_the_command_to_look_and_never_merges(tmp_path):
    branch = report.Branch("night/fix-x", ["Fix x"], 1)
    text = report.render([branch], [{"title": "Price item:dish", "detail": "owner"}], [{"title": "B1", "detail": "x"}])
    assert "git diff main...night/fix-x" in text
    assert "merge" not in text.lower().replace("not merged", "")
    assert "Needs you" in text and "Faraday can retry" in text


def test_write_flag_puts_the_handoff_in_the_data_dir(tmp_path, monkeypatch, capsys):
    import argparse

    from faraday_ops import cli, config

    monkeypatch.setattr(config, "data_dir", lambda cfg: tmp_path)
    args = argparse.Namespace(action="report", write=True)
    assert cli.cmd_nightshift({}, args) == 0
    assert (tmp_path / "nightshift" / "MORNING.md").read_text().startswith("# Night shift handoff")
