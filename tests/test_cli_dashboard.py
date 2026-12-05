"""`faraday dashboard` opens the App's Dashboard view; `faraday workbench` keeps the older Workbench; mounts and Textual stay optional."""
from __future__ import annotations

import argparse
from typing import ClassVar

import pytest

from faraday_ops import cli
from faraday_ops.workbench import host as host_mod


def _args(**overrides):
    payload = {"resume": None, "textual": False, "no_open": False, "url": None, "port": 0}
    payload.update(overrides)
    return argparse.Namespace(**payload)


def _refuse(url):
    raise AssertionError(f"a browser was opened for {url}")


class _FakeHost:
    instances: ClassVar[list[_FakeHost]] = []

    def __init__(self, port: int = 0) -> None:
        self.requested_port = port
        self.closed = False
        self.waited = False
        _FakeHost.instances.append(self)

    def start(self) -> str:
        return "http://127.0.0.1:54321/faraday/?k=launch"

    def url(self, *, launch: bool = True) -> str:
        if launch:
            return "http://127.0.0.1:54321/faraday/?k=launch"
        return "http://127.0.0.1:54321/faraday/"

    def control_ready(self) -> dict[str, bool]:
        return {"socket": True, "token": True}

    def wait(self) -> None:
        self.waited = True

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def fake_host(monkeypatch):
    _FakeHost.instances = []
    monkeypatch.setattr(host_mod, "WorkbenchHost", _FakeHost)
    return _FakeHost


# -- local bundle is the default -------------------------------------------
def test_dashboard_serves_the_local_bundle_and_opens_it(fake_host, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)

    assert cli.cmd_dashboard({}, _args()) == 0

    # The Dashboard view of the App, not the older Workbench page.
    assert opened == ["http://127.0.0.1:54321/faraday/app.html?k=launch#/dashboard"]
    instance = fake_host.instances[-1]
    assert instance.waited is True
    assert instance.closed is True


def test_workbench_command_redirects_to_dashboard_with_retirement_notice(fake_host, monkeypatch, capsys):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)

    assert cli.cmd_workbench({}, _args()) == 0

    assert opened == ["http://127.0.0.1:54321/faraday/app.html?k=launch#/dashboard"]
    assert "retired" in capsys.readouterr().err.lower()
    assert fake_host.instances[-1].closed is True


def test_workbench_is_a_subcommand_and_dashboard_help_names_the_dashboard():
    parser = cli.build_parser()
    namespace = parser.parse_args(["workbench", "--no-open"])
    assert namespace.command == "workbench"
    assert cli._COMMANDS["workbench"] is cli.cmd_workbench
    text = parser.parse_args(["dashboard", "--no-open"])
    assert text.command == "dashboard"


def test_the_local_url_is_the_repository_bundle(fake_host, monkeypatch, capsys):
    monkeypatch.setattr("webbrowser.open", lambda url: True)

    assert cli.cmd_dashboard({}, _args(no_open=True)) == 0

    printed = capsys.readouterr().out
    assert '"mode": "local"' in printed
    assert "http://127.0.0.1:54321/faraday/app.html" in printed
    assert printed.count("#/dashboard") >= 1


def test_no_open_does_not_launch_a_browser(fake_host, monkeypatch):
    monkeypatch.setattr("webbrowser.open", _refuse)

    assert cli.cmd_dashboard({}, _args(no_open=True)) == 0


def test_a_host_that_cannot_start_is_reported(monkeypatch, capsys):
    class _Broken:
        def __init__(self, port: int = 0) -> None:
            self.requested_port = port

        def start(self) -> str:
            raise host_mod.HostError("the workbench web bundle is missing at web/workbench")

    monkeypatch.setattr(host_mod, "WorkbenchHost", _Broken)

    assert cli.cmd_dashboard({}, _args()) == 1
    assert "bundle is missing" in capsys.readouterr().out


# -- the site mount stays an alternative -----------------------------
def test_the_url_flag_opens_an_existing_mount(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(cli, "dashboard_answers", lambda url, timeout=3.0: (True, "HTTP 200"))
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)

    assert cli.cmd_dashboard({}, _args(url="http://127.0.0.1:8123")) == 0
    assert opened == ["http://127.0.0.1:8123/faraday/"]


def test_a_down_mount_is_refused_with_a_hint(monkeypatch, capsys):
    monkeypatch.setattr(cli, "dashboard_answers", lambda url, timeout=3.0: (False, "URLError"))
    monkeypatch.setattr("webbrowser.open", _refuse)

    assert cli.cmd_dashboard({}, _args(url="http://127.0.0.1:8123")) == 1
    printed = capsys.readouterr().out
    assert "not answering" in printed
    assert "--textual" in printed


def test_the_dashboard_url_is_the_origin_plus_faraday():
    cfg = {"operator": {"site": {"url": "http://127.0.0.1:8123/"}}}

    assert cli.dashboard_url(cfg) == "http://127.0.0.1:8123/faraday/"


def test_the_dashboard_url_adds_the_missing_trailing_slash():
    cfg = {"operator": {"site": {"url": "http://127.0.0.1:8123"}}}

    assert cli.dashboard_url(cfg) == "http://127.0.0.1:8123/faraday/"


def test_an_explicit_url_wins():
    cfg = {"operator": {"site": {"url": "http://127.0.0.1:8123/"}}}

    assert cli.dashboard_url(cfg, "http://box:9000") == "http://box:9000/faraday/"


# -- the old plane is still reachable --------------------------------------
def test_textual_still_runs_the_control_plane(monkeypatch):
    calls: list[object] = []
    from faraday_ops.dashboard import app as dashboard_app

    monkeypatch.setattr(
        dashboard_app, "run", lambda cfg, resume_id=None: calls.append(resume_id) or 0
    )

    assert cli.cmd_dashboard({}, _args(textual=True, resume="fs-1")) == 0
    assert calls == ["fs-1"]


@pytest.mark.parametrize("status", [200, 302, 401, 403])
def test_an_owner_gate_response_still_means_the_mount_is_up(monkeypatch, status):
    import urllib.error

    def fake_urlopen(request, timeout=3.0):
        raise urllib.error.HTTPError(request.full_url, status, "gate", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    reachable, detail = cli.dashboard_answers("http://127.0.0.1:8123/faraday/")
    assert reachable is True
    assert detail == f"HTTP {status}"


def test_a_refused_connection_is_named_not_raised(monkeypatch):
    def fake_urlopen(request, timeout=3.0):
        raise ConnectionRefusedError("nobody is listening")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    reachable, detail = cli.dashboard_answers("http://127.0.0.1:8123/faraday/")
    assert reachable is False
    assert "ConnectionRefusedError" in detail
