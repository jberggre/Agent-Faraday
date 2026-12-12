"""Tests for the `faraday releases publish` and `faraday releases rollback` CLI commands."""
from __future__ import annotations

from pathlib import Path

from faraday_ops import cli


def _make_site(tmp_path: Path, name: str = "site") -> Path:
    """Create a small site folder with a couple of files."""
    site = tmp_path / name
    site.mkdir()
    (site / "index.html").write_text("<html>hello</html>", encoding="utf-8")
    (site / "style.css").write_text("body { color: red; }", encoding="utf-8")
    return site


def test_publish_then_list_shows_it_live(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    site = _make_site(tmp_path)
    code = cli.main(["releases", "publish", "myapp", str(site), "--environment", "preview"])
    captured = capsys.readouterr()
    assert code == 0
    # The output should mention the release id, environment and status.
    assert "preview" in captured.out
    assert "live" in captured.out

    # Now list should show it.
    code = cli.main(["releases", "list", "myapp"])
    captured = capsys.readouterr()
    assert code == 0
    assert "preview" in captured.out
    assert "live" in captured.out


def test_publish_production_without_yes_exits_1(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    site = _make_site(tmp_path)
    code = cli.main(["releases", "publish", "myapp", str(site), "--environment", "production"])
    captured = capsys.readouterr()
    assert code == 1
    assert "error:" in captured.err
    assert "publishing to production needs the owner's yes" in captured.err


def test_rollback_command_prints_from_and_to(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    site = _make_site(tmp_path)
    # Publish two releases.
    code = cli.main(["releases", "publish", "myapp", str(site), "--environment", "preview"])
    assert code == 0
    (site / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    code = cli.main(["releases", "publish", "myapp", str(site), "--environment", "preview"])
    assert code == 0

    # Roll back.
    code = cli.main(["releases", "rollback", "myapp"])
    captured = capsys.readouterr()
    assert code == 0
    assert "rolled back" in captured.out
    assert "->" in captured.out