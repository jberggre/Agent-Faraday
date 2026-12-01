from __future__ import annotations

import json

from faraday_ops import cli
from faraday_ops import accounts


def test_accounts_list_presets_and_missing_inputs_are_safe(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli.config_mod, "load", lambda _path=None: {})

    assert cli.main(["accounts", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed == {"ok": True, "accounts": []}

    assert cli.main(["accounts", "presets", "--json"]) == 0
    presets = json.loads(capsys.readouterr().out)["presets"]
    assert presets["proton-bridge"] == {
        "host": "127.0.0.1",
        "port": 1143,
        "starttls": True,
    }

    assert cli.main(["accounts", "add", "ics", "--url"]) == 2
    output = capsys.readouterr()
    assert "https://" not in output.out + output.err


def test_accounts_remove_does_not_expose_secret(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli.config_mod, "load", lambda _path=None: {})
    from faraday_ops.accounts import store

    record = store.create_account(
        "imap", "Inbox", ["mail"], {"password": "dont" + "-show-this"}
    )
    assert cli.main(["accounts", "remove", record["id"], "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"removed": record["id"], "ok": True}


def test_accounts_brief_plain_output_keeps_account_labels(monkeypatch, capsys):
    monkeypatch.setattr(cli.config_mod, "load", lambda _path=None: {})
    monkeypatch.setattr(
        accounts,
        "brief",
        lambda: {
            "ok": True,
            "at": "2026-11-30T12:00:00+00:00",
            "accounts": [],
            "calendar": {
                "ok": True,
                "items": [{
                    "start": "2026-11-30T09:00:00+00:00",
                    "title": "Planning",
                    "location": "",
                    "account": "Home",
                }],
                "error": "",
            },
            "tasks": {"ok": True, "items": [], "error": ""},
            "mail": {"ok": True, "items": [], "error": ""},
        },
    )
    assert cli.main(["accounts", "brief"]) == 0
    output = capsys.readouterr().out
    assert "Planning (Home)" in output
