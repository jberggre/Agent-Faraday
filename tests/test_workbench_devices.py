from __future__ import annotations

import socket
from datetime import UTC, datetime, timedelta

import pytest

from faraday_ops.node import identity
from faraday_ops.workbench import devices


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_a_fresh_install_says_why_no_devices_answer(monkeypatch) -> None:
    monkeypatch.setattr(devices, "_rows", lambda: ("", [], "nothing is listening"))

    state = devices.status()

    assert state["hub"]["running"] is False
    assert state["hub"]["problem"] == "nothing is listening"
    assert state["devices"] == []


def test_paired_devices_get_a_code_that_forget_revokes() -> None:
    devices.start_hub(scope="local", port=_free_port())
    try:
        joined = devices.pair("studio")

        assert joined["name"] == "studio"
        assert joined["hub"].startswith("http://127.0.0.1:")
        assert joined["token"]
        assert identity.node_for_token(joined["token"]) == "studio"
        assert joined["steps"][1]["command"].startswith("faraday node join --hub ")

        removed = devices.forget("studio")

        assert removed["removed"] == "studio"
        assert identity.node_for_token(joined["token"]) is None
        assert identity.load_registry().get("nodes", {}) == {}
    finally:
        devices.stop_hub()


def test_stale_nodes_are_listed_offline_and_helpers_are_marked_planned(
    monkeypatch,
) -> None:
    now = datetime.now(UTC)
    rows = [
        {
            "name": "Studio",
            "platform": "Darwin",
            "machine": "arm64",
            "last_seen": (now - timedelta(minutes=5)).isoformat(),
            "capabilities": ["static-site"],
        },
        {
            "name": "Mac",
            "platform": "Linux",
            "machine": "x86_64",
            "last_seen": now.isoformat(),
        },
    ]
    monkeypatch.setattr(devices, "_rows", lambda: ("http://10.0.0.5:8788", rows, ""))

    state = devices.status()

    assert [device["label"] for device in state["devices"]] == ["Mac", "Studio"]
    assert [device["name"] for device in state["devices"]] == ["mac", "studio"]
    mac, studio = state["devices"]
    assert mac["online"] is True
    assert mac["last_seen_ago"] == "just now"
    assert studio["online"] is False
    assert "min ago" in studio["last_seen_ago"]
    assert [item["id"] for item in studio["can"]] == ["host-sites"]
    assert studio["planned"][0]["id"] == "run-helpers"
    assert studio["planned"][0]["planned"] is True


def test_registry_keeps_a_device_in_the_list_while_the_hub_is_closed(
    monkeypatch,
) -> None:
    monkeypatch.setattr(devices, "_rows", lambda: ("", [], "no hub"))
    identity.save_registry(
        {
            "version": 1,
            "nodes": {
                "old": {
                    "name": "old",
                    "last_seen": "2020-01-01T00:00:00+00:00",
                    "capabilities": ["static-site"],
                }
            },
        }
    )

    state = devices.status()

    assert state["devices"][0]["name"] == "old"
    assert state["devices"][0]["online"] is False


def test_publishing_sends_the_site_files_and_the_bind_choice(tmp_path, monkeypatch) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>hello</h1>", encoding="utf-8")
    (project / "logo.bin").write_bytes(b"\xff\xfe")
    calls: list[tuple[str, str, dict, float]] = []

    def fake_run(device, kind, payload=None, *, timeout):
        calls.append((device, kind, payload or {}, timeout))
        return {"site": "site", "port": 8801, "url": "http://127.0.0.1:8801/"}

    monkeypatch.setattr(devices, "_run", fake_run)

    result = devices.publish(project, device="studio", public=True)

    assert result["site"] == "site"
    assert result["url"] == "http://127.0.0.1:8801/"
    device, kind, payload, timeout = calls[0]
    assert (device, kind) == ("studio", "deploy")
    assert payload["bind"] == "0.0.0.0"
    assert timeout >= 60
    files = {item["path"]: item for item in payload["files"]}
    assert files["index.html"]["text"] == "<h1>hello</h1>"
    assert "base64" in files["logo.bin"]


def test_publishing_an_empty_folder_never_reaches_the_network(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        devices, "_run", lambda *args, **kwargs: pytest.fail("no job should be sent")
    )

    with pytest.raises(devices.DeviceError, match="no files"):
        devices.publish(tmp_path, device="studio")


def test_pairing_does_not_open_the_hub_by_itself(monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(devices, "start_hub", lambda **kw: opened.append("yes"))
    monkeypatch.setattr(devices, "status", lambda: {"hub": {"running": False}})

    with pytest.raises(devices.DeviceError, match="Open for devices"):
        devices.pair("studio")
    assert opened == []


def test_the_hub_stays_on_this_computer_unless_network_is_named() -> None:
    for scope in ("", "lan", "Local"):
        state = devices.start_hub(scope=scope, port=_free_port())
        try:
            assert state["hub"]["url"].startswith("http://127.0.0.1:"), scope
        finally:
            devices.stop_hub()


def test_the_hub_token_is_not_sent_when_no_hub_was_started_here(monkeypatch) -> None:
    from faraday_ops.node import hub as hub_mod

    seen: list[str | None] = []

    def fake_urlopen(request, timeout=None):
        seen.append(request.get_header("Authorization"))
        raise hub_mod.URLError("refused")

    monkeypatch.setattr(hub_mod, "urlopen", fake_urlopen)
    monkeypatch.setattr(identity, "read_token", lambda: "secret-owner-token")
    monkeypatch.setattr(devices, "_hub", None)

    state = devices.status()

    assert not any(seen), seen
    assert state["hub"]["running"] is False
