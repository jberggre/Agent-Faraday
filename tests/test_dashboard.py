"""The dashboard: declaration -> units, the editor's refusal paths, the app."""
from __future__ import annotations

import json
import shutil

import pytest

from faraday_ops import paths, units
from faraday_ops.dashboard import control

# A systemctl stand-in that succeeds. macOS has no /bin/true; its true is /usr/bin/true.
_TRUE = shutil.which("true") or "/bin/true"


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


def _daemon(**overrides):
    payload = {
        "name": "daemon",
        "command": ["/bin/true"],
        "cadence": {"tier": "continuous"},
        "gpu_policy": "cpu_only",
    }
    payload.update(overrides)
    return payload


@pytest.fixture()
def declared():
    paths.ensure()
    units.save(
        units.parse_document(
            {
                "daemons": [
                    _daemon(),
                    _daemon(name="daily-refresh", cadence={"tier": "daily_light", "at": "02:30"}),
                ]
            }
        )
    )
    return paths.daemons_file()


def test_the_editor_writes_through_the_declaration_and_applies(declared):
    calls: list[list[str]] = []

    def runner(argv):
        calls.append(argv)
        import subprocess

        return subprocess.CompletedProcess(argv, 0, "", "")

    result = control.edit("daily-refresh", run=True, runner=runner, gpu_policy="local_gpu_exclusive")
    assert result["ok"] is True
    assert result["apply"]["written"]
    stored = json.loads(declared.read_text())
    changed = next(item for item in stored["daemons"] if item["name"] == "daily-refresh")
    assert changed["gpu_policy"] == "local_gpu_exclusive"
    assert ["systemctl", "--user", "daemon-reload"] in calls


def test_an_unknown_daemon_is_refused_without_a_write(declared):
    before = declared.read_text()
    with pytest.raises(units.UnitError, match="no daemon named"):
        control.edit("absent", gpu_policy="cpu_only", run=False)
    assert declared.read_text() == before


def test_an_invalid_field_is_refused_without_a_write(declared):
    before = declared.read_text()
    with pytest.raises(units.UnitError):
        control.edit("daemon", gpu_policy="turbo", run=False)
    assert declared.read_text() == before


def test_a_corrupt_declaration_is_refused_not_rewritten(declared):
    declared.write_text("{not json")
    with pytest.raises(units.UnitError, match="cannot read"):
        control.edit("daemon", gpu_policy="cpu_only", run=False)
    assert declared.read_text() == "{not json"


def test_the_dashboard_shows_drift(declared, monkeypatch):
    units.apply(units.load(), run=False)
    assert control.drift()["ok"] is True
    (paths.units_dir() / "faraday-daemon.service").write_text("[Service]\nExecStart=/bin/true\n")
    assert control.drift()["ok"] is False


def test_apply_all_reports_what_it_did(declared):
    result = control.apply_all(run=False)
    assert result["ok"] is True
    assert set(result["written"]) == {
        "faraday-daemon.service",
        "faraday-daily-refresh.service",
        "faraday-daily-refresh.timer",
    }


def test_the_textual_app_composes_headless():
    import asyncio

    from faraday_ops.dashboard import app

    instance = app.NexusDashboard({"daemon": {}, "models": {}, "offload": {}})

    async def pour():
        async with instance.run_test() as pilot:
            await pilot.pause()
            return len(list(instance.screen.walk_children()))

    assert asyncio.run(pour()) > 0


def test_the_stream_pane_does_not_repeat_the_same_journal_line(monkeypatch):
    import asyncio

    from textual.widgets import RichLog

    from faraday_ops.dashboard import app

    instance = app.NexusDashboard({"daemon": {}, "models": {}, "offload": {}})
    payload = {
        "daemon": {},
        "daemons": [],
        "providers": [],
        "journal": [{"at": "2026-11-23T10:00:00Z", "kind": "tick", "outcome": "ok"}],
    }
    writes: list[str] = []

    def capture(log, content, *args, **kwargs):
        if log.id == "stream":
            writes.append(str(content))
        return log

    async def inspect():
        async with instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            monkeypatch.setattr(RichLog, "write", capture)
            instance._apply(payload)
            instance._apply(payload)
            await pilot.pause()

    asyncio.run(inspect())
    assert len(writes) == 1


def test_the_ask_pane_streams_and_survives_a_mid_turn_nebula_toggle(monkeypatch):
    import asyncio
    import threading

    from textual.widgets import RichLog

    from faraday_ops.dashboard import app

    instance = app.NexusDashboard({"daemon": {}, "models": {}, "offload": {}})
    writes: list[str] = []

    def capture(log, content, *args, **kwargs):
        writes.append(str(content))
        return log

    release = threading.Event()

    def slow_handle(state, line, on_delta=None, approve=None):
        # Blocked until the test has inspected the live region, so the mid-turn
        # assertions do not race a slow or a fast machine.
        if on_delta:
            on_delta("DASH-A")
        release.wait(timeout=5)
        if on_delta:
            on_delta(" DASH-B")
        return {"ok": True, "output": "dash final", "exit": False}

    monkeypatch.setattr(app.repl_mod, "handle", slow_handle)
    monkeypatch.setattr(RichLog, "write", capture)

    async def inspect():
        async with instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            prompt = instance.query_one("#chat-input")
            prompt.value = "stream please"
            await pilot.press("enter")
            for _ in range(30):
                await pilot.pause(0.05)
                if "DASH-A" in instance._chat_stream_buf:
                    break
            assert instance._chat_busy is True
            assert instance.query_one("#chat-live-wrap").display is True
            assert "DASH-A" in instance._chat_stream_buf

            instance.action_toggle_nebula()
            await pilot.pause()
            assert instance.query_one("#rail").display is False
            assert instance._chat_busy is True, "the toggle must not end the turn"
            release.set()

            for _ in range(60):
                await pilot.pause(0.05)
                if not instance._chat_busy:
                    break
            assert instance._chat_busy is False
            assert "DASH-B" in instance._chat_stream_buf
            assert instance.query_one("#chat-live-wrap").display is False
            assert "\n".join(writes).count("dash final") == 1

    asyncio.run(inspect())


def test_the_dashboard_has_an_ask_pane_and_a_nebula():
    import asyncio

    from faraday_ops.dashboard import app

    instance = app.NexusDashboard({"daemon": {}, "models": {}, "offload": {}})

    async def inspect():
        async with instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert instance.query_one("#chat-input") is not None
            assert instance.query_one("#nebula")._hud is not None
            assert instance.query_one("#rail").display is True
            instance.action_toggle_nebula()
            await pilot.pause()
            assert instance.query_one("#rail").display is False

    asyncio.run(inspect())


def test_provider_rows_carry_the_capabilities_the_table_prints(monkeypatch):
    from faraday_ops import offload, state_view

    provider = offload.Provider(
        name="local", mode="batch", command=("/bin/true",), family="local"
    )
    monkeypatch.setattr(state_view.offload_mod, "providers", lambda cfg: {"local": provider})
    monkeypatch.setattr(state_view.offload_mod, "provider_health", lambda cfg, now=None: {})
    monkeypatch.setattr(state_view.offload_mod, "read_secrets", lambda cfg: {})
    rows = state_view._providers({})
    assert rows and "code" in rows[0].capabilities
    assert "code" in rows[0].as_dict()["capabilities"]


def test_refused_blocked_journal_entries_are_waiting_in_the_snapshot(
    monkeypatch, tmp_path
):
    from faraday_ops import state_view, work_queue

    journal = tmp_path / "journal.jsonl"
    journal.write_text(
        json.dumps(
            {
                "ok": False,
                "refused": True,
                "outcome": "blocked",
                "reason": "desk busy: interactive lease held",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        work_queue, "journal_path", lambda _cfg: journal
    )

    row = state_view._journal({})[0]

    assert row["dashboard_state"] == "waiting"
    assert row["reason"] == "desk busy: interactive lease held"


def test_optional_missing_provider_is_neutral_in_the_snapshot(monkeypatch):
    from faraday_ops import offload, state_view

    provider = offload.Provider(
        name="hermes",
        mode="batch",
        command=("hermes", "{prompt}"),
        optional=True,
    )
    monkeypatch.setattr(state_view.offload_mod, "providers", lambda _cfg: {"hermes": provider})
    monkeypatch.setattr(state_view.offload_mod, "provider_health", lambda _cfg, now=None: {})
    monkeypatch.setattr(state_view.offload_mod, "read_secrets", lambda _cfg: {})
    monkeypatch.setattr(state_view.shutil, "which", lambda _binary: None)

    row = state_view._providers({})[0].as_dict()

    assert row["state"] == "not-installed"
    assert row["optional"] is True
    assert "optional provider" in row["reason"].lower()


def test_hermes_and_antigravity_are_declared_optional():
    from faraday_ops import config, offload

    providers = offload.providers(config.load())

    assert providers["hermes"].optional is True
    assert providers["antigravity"].optional is True


def test_a_cadence_edit_rewrites_only_the_changed_timer(declared, tmp_path):
    render = tmp_path / "render"
    units.apply(units.load(), unit_dir=render, run=False)

    result = control.edit(
        "daily-refresh",
        cadence={"tier": "daily_light", "at": "05:15"},
        run=False,
        unit_dir=render,
    )

    assert result["ok"] is True
    assert result["apply"]["written"] == ["faraday-daily-refresh.timer"]
    assert "OnCalendar=*-*-* 5:15:00" in (render / "faraday-daily-refresh.timer").read_text()
    assert "5:15" not in (render / "faraday-daemon.service").read_text()
    stored = json.loads(declared.read_text())
    changed = next(item for item in stored["daemons"] if item["name"] == "daily-refresh")
    assert changed["cadence"]["at"] == "05:15"


def test_a_command_env_and_approval_edit_rewrites_only_that_service(declared, tmp_path):
    render = tmp_path / "render"
    units.apply(units.load(), unit_dir=render, run=False)
    before = (render / "faraday-daemon.service").read_text()

    result = control.edit(
        "daily-refresh",
        command="/bin/true --edited",
        env={"FARADAY_TEST": "one"},
        approval="manual",
        run=False,
        unit_dir=render,
    )

    assert result["ok"] is True
    assert result["apply"]["written"] == ["faraday-daily-refresh.service"]
    service = (render / "faraday-daily-refresh.service").read_text()
    assert "ExecStart=/bin/true --edited" in service
    assert "Environment=FARADAY_TEST=one" in service
    assert (render / "faraday-daemon.service").read_text() == before
    stored = json.loads(declared.read_text())
    changed = next(item for item in stored["daemons"] if item["name"] == "daily-refresh")
    assert changed["command"] == ["/bin/true", "--edited"]
    assert changed["env"] == {"FARADAY_TEST": "one"}
    assert changed["approval"] == "manual"


def test_a_relative_command_is_refused_before_the_declaration_is_written(declared):
    before = declared.read_text()

    with pytest.raises(units.UnitError, match=r"command\[0\] must be absolute"):
        control.edit("daemon", command="./relative-binary", run=False)

    assert declared.read_text() == before


def test_bad_env_and_bad_cadence_are_refused_without_a_write(declared):
    before = declared.read_text()

    with pytest.raises(units.UnitError, match="environment name"):
        control.edit("daemon", env={"BAD NAME": "one"}, run=False)
    assert declared.read_text() == before

    with pytest.raises(units.UnitError, match="HH:MM"):
        control.edit("daemon", cadence={"at": "99:99"}, run=False)
    assert declared.read_text() == before


def test_parse_env_refuses_a_malformed_line_and_a_newline_value():
    assert units.parse_env("A=1\n# ignored\nB=two words") == {"A": "1", "B": "two words"}
    with pytest.raises(units.UnitError, match="not KEY=VALUE"):
        units.parse_env("A=1\nNO-EQUALS")
    with pytest.raises(units.UnitError, match="environment name"):
        units.parse_env("BAD NAME=one")
    with pytest.raises(units.UnitError, match="single line"):
        units.parse_env({"A": "one\ntwo"})


async def _wait_for(pilot, predicate, tries: int = 400):
    for _ in range(tries):
        await pilot.pause(0.02)
        if predicate():
            return
    raise AssertionError("condition did not become true")


def test_the_pilot_populates_panes_from_a_real_snapshot(declared, monkeypatch, tmp_path):
    import asyncio

    from textual.widgets import DataTable, Static, TabbedContent

    from faraday_ops.dashboard import app

    monkeypatch.setenv("FARADAY_SYSTEMCTL", _TRUE)
    units.apply(units.load(), run=False)
    instance = app.NexusDashboard(
        {"daemon": {}, "models": {}, "offload": {}},
        socket_path=str(tmp_path / "dash.sock"),
    )

    async def inspect():
        async with instance.run_test(size=(120, 40)) as pilot:
            await _wait_for(pilot, lambda: instance.snap is not None)
            instance.query_one(TabbedContent).active = "tab-daemons"
            await pilot.pause()
            fleet = instance.query_one("#fleet", DataTable)
            daemons = instance.query_one("#daemons", DataTable)
            assert fleet.row_count == 2
            assert daemons.row_count == 2
            status = str(instance.query_one("#status", Static).render())
            assert "daemons 0/2" in status
            assert set(instance._daemon_keys) == {"daemon", "daily-refresh"}

    asyncio.run(inspect())


def test_the_pilot_edits_a_daemon_and_rewrites_only_that_unit(declared, monkeypatch, tmp_path):
    import asyncio

    from textual.widgets import DataTable, Input, Select, TabbedContent, TextArea

    from faraday_ops.dashboard import app

    monkeypatch.setenv("FARADAY_SYSTEMCTL", _TRUE)
    units.apply(units.load(), run=False)
    instance = app.NexusDashboard(
        {"daemon": {}, "models": {}, "offload": {}},
        socket_path=str(tmp_path / "dash.sock"),
    )

    async def inspect():
        async with instance.run_test(size=(120, 40)) as pilot:
            await _wait_for(pilot, lambda: instance.snap is not None)
            instance.query_one(TabbedContent).active = "tab-daemons"
            await pilot.pause()
            table = instance.query_one("#daemons", DataTable)
            table.focus()
            table.move_cursor(row=instance._daemon_keys.index("daily-refresh"))
            await pilot.pause()
            await pilot.press("c")
            await pilot.pause()
            assert isinstance(instance.screen, app.DaemonEditor)

            editor = instance.screen
            editor.query_one("#edit-command", Input).value = "/bin/true --edited"
            editor.query_one("#edit-cadence-tier", Select).value = "daily_light"
            editor.query_one("#edit-cadence-at", Input).value = "05:15"
            editor.query_one("#edit-approval", Select).value = "manual"
            editor.query_one("#edit-env", TextArea).text = "FARADAY_TEST=one"
            await pilot.click("#editor-save")
            await _wait_for(pilot, lambda: instance._last_edit is not None)

            assert instance._last_edit is not None
            assert instance._last_edit["ok"] is True
            written = instance._last_edit["apply"]["written"]
            assert "faraday-daily-refresh.service" in written
            assert "faraday-daily-refresh.timer" in written
            assert "faraday-daemon.service" not in written
            assert "faraday-daemon.timer" not in written
            stored = json.loads(declared.read_text())
            changed = next(item for item in stored["daemons"] if item["name"] == "daily-refresh")
            assert changed["command"] == ["/bin/true", "--edited"]
            assert changed["cadence"]["at"] == "05:15"
            assert changed["approval"] == "manual"
            assert changed["env"] == {"FARADAY_TEST": "one"}

    asyncio.run(inspect())


def test_the_pilot_refuses_a_bad_cadence_in_the_modal_without_a_write(declared, monkeypatch, tmp_path):
    import asyncio

    from textual.widgets import DataTable, Input, Static, TabbedContent, TextArea

    from faraday_ops.dashboard import app

    monkeypatch.setenv("FARADAY_SYSTEMCTL", _TRUE)
    units.apply(units.load(), run=False)
    before = declared.read_text()
    instance = app.NexusDashboard(
        {"daemon": {}, "models": {}, "offload": {}},
        socket_path=str(tmp_path / "dash.sock"),
    )

    async def inspect():
        async with instance.run_test(size=(120, 40)) as pilot:
            await _wait_for(pilot, lambda: instance.snap is not None)
            instance.query_one(TabbedContent).active = "tab-daemons"
            await pilot.pause()
            table = instance.query_one("#daemons", DataTable)
            table.focus()
            table.move_cursor(row=instance._daemon_keys.index("daemon"))
            await pilot.pause()
            await pilot.press("c")
            await pilot.pause()
            editor = instance.screen
            assert isinstance(editor, app.DaemonEditor)
            editor.query_one("#edit-cadence-at", Input).value = "99:99"
            await pilot.pause()
            await pilot.click("#editor-save")
            await _wait_for(
                pilot,
                lambda: "HH:MM"
                in str(editor.query_one("#editor-error", Static).render()),
            )

            assert isinstance(instance.screen, app.DaemonEditor)
            error = str(editor.query_one("#editor-error", Static).render())
            assert "HH:MM" in error
            assert instance._last_edit is None
            assert declared.read_text() == before

            editor.query_one("#edit-cadence-at", Input).value = "02:30"
            editor.query_one("#edit-env", TextArea).text = "BAD NAME=one"
            assert editor.query_one("#edit-cadence-at", Input).value == "02:30"
            assert editor.query_one("#edit-env", TextArea).text == "BAD NAME=one"
            await pilot.pause()
            await pilot.press("ctrl+s")
            await _wait_for(
                pilot,
                lambda: "environment name"
                in str(editor.query_one("#editor-error", Static).render()),
            )

            assert isinstance(instance.screen, app.DaemonEditor)
            error = str(editor.query_one("#editor-error", Static).render())
            assert "environment name" in error
            assert instance._last_edit is None
            assert declared.read_text() == before

    asyncio.run(inspect())
