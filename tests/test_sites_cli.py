"""`faraday site new|list|remove`."""

from __future__ import annotations

import json

from faraday_ops import cli, sites


def test_new_scaffolds_registers_and_says_how_to_host(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    target = tmp_path / "mysite"
    code = cli.main(["site", "new", "My Site", "--dir", str(target), "--port", "8300"])
    out = capsys.readouterr().out
    assert code == 0
    assert (target / "dashboard.html").is_file()
    assert "systemctl --user enable --now my-site.service" in out
    assert "http://127.0.0.1:8300/dashboard" in out
    assert [row["slug"] for row in sites.load()] == ["my-site"]


def test_list_and_remove(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    cli.main(["site", "new", "A", "--dir", str(tmp_path / "a"), "--port", "8301"])
    capsys.readouterr()
    assert cli.main(["site", "list", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["slug"] == "a"
    assert cli.main(["site", "remove", "a"]) == 0
    assert sites.load() == []
    assert (tmp_path / "a" / "dashboard.html").is_file(), "remove unregisters; it never deletes files"


def test_new_refuses_a_used_port(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    cli.main(["site", "new", "A", "--dir", str(tmp_path / "a"), "--port", "8302"])
    code = cli.main(["site", "new", "B", "--dir", str(tmp_path / "b"), "--port", "8302"])
    assert code == 1
    assert "already used" in capsys.readouterr().err
