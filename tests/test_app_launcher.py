"""The App launcher uses a detached browser app when one is installed."""
from __future__ import annotations

import argparse
import subprocess
from typing import ClassVar

import pytest

from faraday_ops import app_launcher, cli
from faraday_ops.workbench import host as host_mod


def test_find_chromeless_browser_uses_the_first_available_executable():
    checked: list[str] = []

    def which(name: str) -> str | None:
        checked.append(name)
        return f"/usr/bin/{name}" if name in ("chromium", "google-chrome-stable") else None

    assert app_launcher.find_chromeless_browser(which=which, platform="linux") == [
        "/usr/bin/google-chrome-stable"
    ]
    assert checked == ["google-chrome", "google-chrome-stable"]


def test_find_chromeless_browser_returns_none_when_nothing_is_installed():
    assert app_launcher.find_chromeless_browser(
        which=lambda _name: None, platform="linux", exists=lambda _path: False
    ) is None


@pytest.mark.parametrize(
    ("platform", "wanted"),
    [
        (
            "darwin",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ),
        (
            "win32",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
    ],
)
def test_find_chromeless_browser_checks_platform_app_paths(platform, wanted):
    assert app_launcher.find_chromeless_browser(
        which=lambda _name: None,
        platform=platform,
        exists=lambda path: path == wanted,
    ) == [wanted]


def test_open_app_starts_a_detached_chromeless_browser():
    calls: list[tuple[list[str], dict]] = []

    def popen(argv, **kwargs):
        calls.append((argv, kwargs))

    assert app_launcher.open_app(
        "http://127.0.0.1:8123/faraday/app.html?k=secret",
        find=lambda: ["/usr/bin/chromium"],
        popen=popen,
        open_browser=lambda _url: pytest.fail("unexpected browser fallback"),
    ) == "chromeless"
    assert calls == [
        (
            [
                "/usr/bin/chromium",
                "--app=http://127.0.0.1:8123/faraday/app.html?k=secret",
            ],
            {
                "start_new_session": True,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            },
        )
    ]


@pytest.mark.parametrize("popen_raises", [False, True])
def test_open_app_falls_back_to_the_default_browser(popen_raises):
    urls: list[str] = []

    def popen(*_args, **_kwargs):
        if popen_raises:
            raise OSError("browser could not start")

    result = app_launcher.open_app(
        "http://127.0.0.1/faraday/app.html",
        find=lambda: ["/usr/bin/chrome"] if popen_raises else None,
        popen=popen,
        open_browser=lambda url: urls.append(url) or True,
    )
    assert result == "browser"
    assert urls == ["http://127.0.0.1/faraday/app.html"]


def test_open_app_reports_when_both_browser_options_fail():
    assert app_launcher.open_app(
        "http://127.0.0.1/faraday/app.html",
        find=lambda: None,
        open_browser=lambda _url: False,
    ) == "none"


class _FakeHost:
    instances: ClassVar[list[_FakeHost]] = []

    def __init__(self, port: int = 0) -> None:
        self.requested_port = port
        self.closed = False
        self.waited = False
        self.instances.append(self)

    def start(self) -> str:
        return "http://127.0.0.1:54321/faraday/?k=launch"

    def url(self, *, launch: bool = True) -> str:
        if launch:
            return self.start()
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


def test_app_no_open_prints_its_launch_url_without_opening_it(fake_host, monkeypatch, capsys):
    opened: list[str] = []
    monkeypatch.setattr(cli, "open_app", lambda url: opened.append(url) or "chromeless")

    assert cli.cmd_app({}, argparse.Namespace(no_open=True, port=0)) == 0

    assert opened == []
    assert capsys.readouterr().out.count("http://127.0.0.1:54321/faraday/app.html?k=launch") == 1
    instance = fake_host.instances[-1]
    assert instance.waited is True
    assert instance.closed is True


def test_app_opens_the_printed_app_url(fake_host, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(cli, "open_app", lambda url: opened.append(url) or "chromeless")

    assert cli.cmd_app({}, argparse.Namespace(no_open=False, port=0)) == 0

    assert opened == ["http://127.0.0.1:54321/faraday/app.html?k=launch"]


def _stub_cli_main_setup(monkeypatch):
    monkeypatch.setattr(cli.color_mod, "configure", lambda *_args: None)
    monkeypatch.setattr(cli.verbosity_mod, "configure", lambda *_args: None)
    monkeypatch.setattr(cli.verbosity_mod, "detail", lambda *_args: None)


@pytest.mark.parametrize("default", ["console", "unexpected", None])
def test_bare_faraday_keeps_the_terminal_console_unless_app_is_configured(
    monkeypatch, default
):
    _stub_cli_main_setup(monkeypatch)
    config = {"ui": {}} if default is None else {"ui": {"default": default}}
    monkeypatch.setattr(cli.config_mod, "load", lambda _path=None: config)
    calls: list[str] = []
    monkeypatch.setitem(
        cli._COMMANDS, "repl", lambda _cfg, _args: calls.append("console") or 0
    )
    monkeypatch.setitem(cli._COMMANDS, "app", lambda _cfg, _args: calls.append("app") or 0)

    assert cli.main([]) == 0
    assert calls == ["console"]


def test_bare_faraday_opens_the_app_when_configured(monkeypatch):
    _stub_cli_main_setup(monkeypatch)
    monkeypatch.setattr(cli.config_mod, "load", lambda _path=None: {"ui": {"default": "app"}})
    calls: list[str] = []
    monkeypatch.setitem(
        cli._COMMANDS, "repl", lambda _cfg, _args: calls.append("console") or 0
    )
    monkeypatch.setitem(cli._COMMANDS, "app", lambda _cfg, _args: calls.append("app") or 0)

    assert cli.main([]) == 0
    assert calls == ["app"]



def test_app_live_and_node_flags_print_and_open_live_urls(fake_host, monkeypatch, capsys):
    opened: list[str] = []
    monkeypatch.setattr(cli, "open_app", lambda url: opened.append(url) or "chromeless")

    args_live = cli.build_parser().parse_args(["app", "--live", "--no-open"])
    assert cli.cmd_app({}, args_live) == 0
    assert opened == []
    assert "http://127.0.0.1:54321/faraday/live.html?k=launch" in capsys.readouterr().out

    args_node = cli.build_parser().parse_args(["app", "--node"])
    assert cli.cmd_app({}, args_node) == 0
    assert opened == ["http://127.0.0.1:54321/faraday/live.html?node=1&k=launch"]
