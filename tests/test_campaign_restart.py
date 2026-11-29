"""Starting the campaign again clears the STOP file the owner left to stop it."""

from __future__ import annotations

from pathlib import Path

from faraday_ops import bootcheck


def test_starting_the_campaign_removes_the_stop_file(tmp_path: Path, monkeypatch) -> None:
    script = tmp_path / "cycle.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "STOP").write_text("")
    monkeypatch.setattr(bootcheck, "CAMPAIGN_SCRIPT", script)
    monkeypatch.setattr(bootcheck, "CAMPAIGN_TREE", tree)
    monkeypatch.setattr(bootcheck, "campaign_is_running", lambda: False)
    bootcheck.start_campaign()
    assert not (tree / "STOP").exists()
