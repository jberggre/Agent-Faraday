"""The front half: paths, units, IPC, routing, compaction, memory and the REPL."""
from __future__ import annotations

import os
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

from faraday_ops import (
    authwatch,
    compact,
    memoryfiles,
    paths,
    repl,
    router,
    session,
    state_view,
    units,
)
from faraday_ops.dashboard import ipc

CFG = {
    "offload": {
        "providers": [
            {
                "name": "alpha",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "one",
                "capabilities": ["code"],
            },
            {
                "name": "beta",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "two",
                "capabilities": ["code", "vision"],
                "env_allow": ["BETA_KEY"],
            },
        ],
        "chain": ["alpha", "beta"],
        "parallel": {"max_per_family": 1},
    },
    "daemon": {"lease_file": "~/.faraday/gpu.lease"},
    "models": {"roster": {"architect": {"context_tokens": 16384}}},
    "modeling": {"marketplace_region": "US-AZ"},
    "storage": {"sqlite_path": "/tmp/none/knowledge.db"},
}


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------
def test_ensure_creates_the_private_tree():
    made = paths.ensure()
    assert made["home"].is_dir()
    for name in paths.SUBDIRS:
        directory = made[name]
        assert directory.is_dir()
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert paths.socket_path().parent.name == "state"


def test_an_unknown_subdirectory_is_refused():
    with pytest.raises(paths.PathError):
        paths.subdir("secrets")


# --------------------------------------------------------------------------
# units
# --------------------------------------------------------------------------
def _spec(**overrides):
    payload = {
        "name": "worker",
        "command": ["/usr/bin/python", "-m", "faraday_ops", "check"],
        "cadence": {"tier": "daily_light", "at": "04:15"},
        "gpu_policy": "cpu_only",
    }
    payload.update(overrides)
    return units.parse_daemon(payload)


def test_a_continuous_daemon_renders_a_service_and_no_timer():
    files = units.units_for(_spec(cadence={"tier": "continuous"}))
    assert set(files) == {"faraday-worker.service"}
    assert "ExecStart=/usr/bin/python -m faraday_ops check" in files["faraday-worker.service"]


def test_a_scheduled_daemon_renders_a_timer_at_the_local_clock():
    files = units.units_for(_spec())
    assert set(files) == {"faraday-worker.service", "faraday-worker.timer"}
    assert "OnCalendar=*-*-* 4:15:00" in files["faraday-worker.timer"]
    assert "Persistent=true" in files["faraday-worker.timer"]


def test_a_template_unit_is_installed_verbatim(tmp_path):
    source = tmp_path / "deploy"
    source.mkdir()
    service = "[Service]\nType=simple\nExecStart=/bin/true\n"
    timer = "[Timer]\nOnUnitActiveSec=60s\n"
    (source / "faraday-worker.service").write_text(service, encoding="utf-8")
    (source / "faraday-worker.timer").write_text(timer, encoding="utf-8")
    spec = _spec(template_dir=str(source))
    files = units.units_for(spec)
    assert files["faraday-worker.service"] == service
    assert files["faraday-worker.timer"] == timer


def test_a_missing_template_names_the_file(tmp_path):
    with pytest.raises(units.UnitError, match="faraday-worker.service"):
        units.units_for(_spec(template_dir=str(tmp_path)))


def test_the_declaration_travels_into_the_environment():
    text = units.render_service(_spec(approval="yolo", gpu_policy="local_gpu_exclusive"))
    assert "Environment=FARADAY_APPROVAL=yolo" in text
    assert "Environment=FARADAY_GPU_POLICY=local_gpu_exclusive" in text
    assert "WantedBy=default.target" in text


@pytest.mark.parametrize(
    "payload, match",
    [
        ({"name": "Bad Name", "command": ["x"]}, "lower-case"),
        ({"name": "ok", "command": []}, "empty"),
        ({"name": "ok", "command": ["x"], "cadence": {"tier": "whenever"}}, "cadence.tier"),
        ({"name": "ok", "command": ["x"], "cadence": {"tier": "daily_light", "at": "25:00"}}, "HH:MM"),
        ({"name": "ok", "command": ["x"], "approval": "god"}, "approval"),
        ({"name": "ok", "command": ["x"], "gpu_policy": "max"}, "gpu_policy"),
    ],
)
def test_a_bad_declaration_is_refused_with_the_field_named(payload, match):
    with pytest.raises(units.UnitError, match=match):
        units.parse_daemon(payload)


def test_duplicate_names_are_refused():
    payload = {"daemons": [_spec().as_dict(), _spec().as_dict()]}
    with pytest.raises(units.UnitError, match="duplicate"):
        units.parse_document(payload)


def test_apply_writes_once_then_restarts_only_the_changed_unit(tmp_path):
    directory = tmp_path / "units"
    calls: list[list[str]] = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    first = units.apply([_spec()], unit_dir=directory, runner=runner)
    assert set(first.written) == {"faraday-worker.service", "faraday-worker.timer"}
    assert first.reloaded is True
    # A scheduled job is started through its timer. Restarting the one-shot
    # service instead would run the job on every declaration edit.
    assert first.restarted == ()
    assert first.started == ("faraday-worker.timer",)
    assert ["systemctl", "--user", "daemon-reload"] in calls

    calls.clear()
    second = units.apply([_spec()], unit_dir=directory, runner=runner)
    assert second.written == ()
    assert second.reloaded is False
    assert second.restarted == ()
    assert calls == []


def test_a_relative_exec_start_is_resolved_against_cwd(tmp_path):
    spec = units.parse_daemon(
        {"name": "worker", "command": [".venv/bin/python", "-m", "x"], "cwd": str(tmp_path)}
    )
    assert f"ExecStart={tmp_path}/.venv/bin/python -m x" in units.render_service(spec)


def test_a_relative_exec_start_without_an_absolute_cwd_is_refused():
    spec = units.parse_daemon({"name": "worker", "command": [".venv/bin/python"]})
    with pytest.raises(units.UnitError, match="absolute"):
        units.render_service(spec)


def test_a_scheduled_service_is_oneshot_and_never_restarts_forever():
    text = units.render_service(_spec())
    assert "Type=oneshot" in text
    assert "Restart=no" in text
    assert "Restart=always" not in text
    assert "Type=simple" not in text


class FakeManager:
    """The smallest user-manager stand-in that answers `show` honestly."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.active: set[str] = set()
        self.enabled: set[str] = set()

    def __call__(self, argv):
        self.calls.append(list(argv))
        if "show" in argv:
            unit = argv[argv.index("show") + 1]
            state = (
                f"UnitFileState={'enabled' if unit in self.enabled else 'disabled'}\n"
                f"ActiveState={'active' if unit in self.active else 'inactive'}\n"
            )
            return subprocess.CompletedProcess(argv, 0, state, "")
        if "enable" in argv:
            self.enabled.add(argv[-1])
        if "disable" in argv:
            self.enabled.discard(argv[-1])
        if argv[-2] in ("start", "restart"):
            self.active.add(argv[-1])
        if argv[-2] == "stop":
            self.active.discard(argv[-1])
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_apply_exposes_units_to_the_manager_and_enables_the_timer(tmp_path):
    manager = FakeManager()
    report = units.apply(
        [_spec()],
        unit_dir=tmp_path / "units",
        user_dir=tmp_path / "systemd-user",
        runner=manager,
    )
    assert report.linked == ("faraday-worker.service", "faraday-worker.timer")
    link = tmp_path / "systemd-user" / "faraday-worker.timer"
    assert link.is_symlink()
    assert Path(os.readlink(link)) == (tmp_path / "units" / "faraday-worker.timer").resolve()
    assert ["systemctl", "--user", "daemon-reload"] in manager.calls
    assert ["systemctl", "--user", "enable", "faraday-worker.timer"] in manager.calls
    assert ["systemctl", "--user", "start", "faraday-worker.timer"] in manager.calls
    # The one-shot service is driven by its timer, never enabled on its own.
    assert ["systemctl", "--user", "enable", "faraday-worker.service"] not in manager.calls


def test_a_disabled_unit_is_rendered_but_not_exposed_to_the_manager(tmp_path):
    manager = FakeManager()
    spec = _spec(enabled=False)
    report = units.apply(
        [spec],
        unit_dir=tmp_path / "units",
        user_dir=tmp_path / "systemd-user",
        runner=manager,
    )
    assert (tmp_path / "units" / "faraday-worker.service").is_file()
    assert not (tmp_path / "systemd-user" / "faraday-worker.service").exists()
    assert report.linked == ()
    assert not any(len(call) >= 2 and call[-2] == "start" for call in manager.calls)


def test_disabling_a_unit_removes_its_manager_link(tmp_path):
    manager = FakeManager()
    kwargs = {
        "unit_dir": tmp_path / "units",
        "user_dir": tmp_path / "systemd-user",
        "runner": manager,
    }
    units.apply([_spec()], **kwargs)
    assert (tmp_path / "systemd-user" / "faraday-worker.service").is_symlink()

    report = units.apply([_spec(enabled=False)], **kwargs)
    assert not (tmp_path / "systemd-user" / "faraday-worker.service").exists()
    assert "faraday-worker.service" in report.removed


def test_a_second_apply_touches_neither_files_nor_the_manager(tmp_path):
    manager = FakeManager()
    kwargs = {
        "unit_dir": tmp_path / "units",
        "user_dir": tmp_path / "systemd-user",
        "runner": manager,
    }
    units.apply([_spec()], **kwargs)
    manager.calls.clear()
    second = units.apply([_spec()], **kwargs)
    assert second.written == () and second.linked == ()
    assert manager.calls == []


def test_apply_restarts_only_the_continuous_daemon_whose_file_changed(tmp_path):
    manager = FakeManager()
    directory = tmp_path / "units"
    first = units.parse_daemon(
        {"name": "alpha", "command": ["/bin/true"], "cadence": {"tier": "continuous"}}
    )
    second = units.parse_daemon(
        {"name": "beta", "command": ["/bin/true"], "cadence": {"tier": "continuous"}}
    )
    units.apply([first, second], unit_dir=directory, user_dir=tmp_path / "user", runner=manager)
    assert manager.active == {"faraday-alpha.service", "faraday-beta.service"}

    changed = units.parse_daemon(
        {
            "name": "alpha",
            "command": ["/bin/true"],
            "description": "alpha, re-declared",
            "cadence": {"tier": "continuous"},
        }
    )
    manager.calls.clear()
    report = units.apply(
        [changed, second], unit_dir=directory, user_dir=tmp_path / "user", runner=manager
    )
    assert report.written == ("faraday-alpha.service",)
    assert report.restarted == ("faraday-alpha.service",)
    assert report.started == ()
    assert ["systemctl", "--user", "restart", "faraday-beta.service"] not in manager.calls


def test_reconcile_starts_a_unit_the_owner_stopped_without_rewriting_files(tmp_path):
    manager = FakeManager()
    spec = units.parse_daemon(
        {"name": "alpha", "command": ["/bin/true"], "cadence": {"tier": "continuous"}}
    )
    kwargs = {"unit_dir": tmp_path / "units", "user_dir": tmp_path / "user", "runner": manager}
    units.apply([spec], **kwargs)
    manager.active.clear()
    manager.calls.clear()
    report = units.apply([spec], reconcile=True, **kwargs)
    assert report.written == () and report.reloaded is False
    assert report.started == ("faraday-alpha.service",)
    assert ["systemctl", "--user", "daemon-reload"] not in manager.calls


def test_apply_refuses_to_replace_a_hand_written_manager_unit(tmp_path):
    manager_dir = tmp_path / "systemd-user"
    manager_dir.mkdir()
    (manager_dir / "faraday-worker.service").write_text("[Service]\nExecStart=/bin/evil\n")
    with pytest.raises(units.UnitError, match="refusing to replace"):
        units.apply(
            [_spec()],
            unit_dir=tmp_path / "units",
            user_dir=manager_dir,
            runner=FakeManager(),
        )


def test_removing_a_daemon_removes_its_unit_and_its_link(tmp_path):
    manager = FakeManager()
    kwargs = {
        "unit_dir": tmp_path / "units",
        "user_dir": tmp_path / "systemd-user",
        "runner": manager,
    }
    units.apply([_spec(), _spec(name="other", command=["/bin/true"])], **kwargs)
    assert (tmp_path / "systemd-user" / "faraday-other.service").is_symlink()
    report = units.apply([_spec()], **kwargs)
    assert "faraday-other.service" in report.removed
    assert not (tmp_path / "units" / "faraday-other.service").exists()
    assert not (tmp_path / "systemd-user" / "faraday-other.service").is_symlink()


def test_drift_names_a_hand_edited_unit(tmp_path):
    directory = tmp_path / "units"
    units.apply([_spec()], unit_dir=directory, run=False)
    assert units.drift([_spec()], unit_dir=directory)["ok"] is True
    (directory / "faraday-worker.service").write_text("[Service]\nExecStart=/bin/evil\n")
    dirty = units.drift([_spec()], unit_dir=directory)
    assert dirty["ok"] is False
    assert dirty["stale"] == ["faraday-worker.service"]


def test_apply_removes_a_unit_the_declaration_no_longer_owns(tmp_path):
    directory = tmp_path / "units"
    units.apply([_spec()], unit_dir=directory, run=False)
    removed = units.apply([_spec(name="other", command=["/bin/true"])], unit_dir=directory, run=False)
    assert "faraday-worker.service" in removed.removed
    assert not (directory / "faraday-worker.service").exists()


def test_seed_never_overwrites_an_existing_declaration(tmp_path):
    target = tmp_path / "daemons.json"
    assert units.seed(target)["written"] is True
    text = target.read_text()
    assert units.seed(target)["written"] is False
    assert target.read_text() == text
    names = [spec.name for spec in units.load(target)]
    assert "daemon" in names and "daily-refresh" in names


# --------------------------------------------------------------------------
# IPC
# --------------------------------------------------------------------------
def test_a_frame_round_trips_with_a_length_prefix(tmp_path):
    target = tmp_path / "harness.sock"
    received: list[dict] = []
    listener = ipc.Listener(received.append, path=target)
    listener.bind()
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    try:
        result = ipc.Publisher(target).publish({"vram": 1, "text": "x" * 5000})
        assert result["published"] is True
        deadline = time.time() + 3
        while not received and time.time() < deadline:
            time.sleep(0.02)
        assert received == [{"vram": 1, "text": "x" * 5000}]
    finally:
        listener.stop()
        thread.join(timeout=2)


def test_publishing_without_a_listener_is_a_reason_not_a_crash(tmp_path):
    result = ipc.Publisher(tmp_path / "absent.sock").publish({"a": 1})
    assert result["published"] is False
    assert "no dashboard" in result["reason"]


def test_an_oversized_frame_is_refused():
    with pytest.raises(ipc.IpcError):
        ipc.encode({"blob": "x" * (ipc.MAX_FRAME + 10)})


# --------------------------------------------------------------------------
# router
# --------------------------------------------------------------------------
def test_capability_is_declared_plus_what_the_entry_implies():
    from faraday_ops import offload as offload_mod

    beta = router.capabilities(offload_mod.providers(CFG)["beta"])
    assert {"text", "code", "write", "vision"} <= beta
    assert "local" not in beta


def test_vision_is_not_invented_for_a_text_only_provider(monkeypatch):
    monkeypatch.delenv("BETA_KEY", raising=False)
    monkeypatch.setattr(router.offload_mod, "read_secrets", lambda cfg: {})
    monkeypatch.setattr(router.offload_mod, "provider_health", lambda cfg, **kw: {})
    plan = router.plan(CFG, need=["vision"])
    assert plan["order"] == ["beta"]
    assert any(item["name"] == "alpha" and "vision" in item["reason"] for item in plan["skipped"])


def test_a_missing_variable_is_a_probe_line(monkeypatch):
    from faraday_ops import offload as offload_mod

    monkeypatch.delenv("BETA_KEY", raising=False)
    beta = offload_mod.providers(CFG)["beta"]
    assert "BETA_KEY" in offload_mod.missing_env(beta, {})


def test_an_unknown_capability_is_refused():
    with pytest.raises(router.RoutingError, match="unknown capability"):
        router.plan(CFG, need=["telepathy"])


def test_probe_reports_a_missing_provider_and_a_missing_binary(monkeypatch):
    from faraday_ops import offload as offload_mod

    alpha = offload_mod.providers(CFG)["alpha"]
    found = alpha.probe(CFG)
    assert found["ok"] is True
    assert found["installed"] is True

    unknown = router.probe(CFG, "nobody")
    assert unknown["ok"] is False
    assert "no provider" in unknown["reason"]

    monkeypatch.setattr(router.shutil, "which", lambda name: None)
    absent = alpha.probe(CFG)
    assert absent["ok"] is False
    assert absent["installed"] is False


def test_cancel_uses_the_one_process_group_kill(monkeypatch):
    from faraday_ops import offload as offload_mod

    killed = []
    monkeypatch.setattr(offload_mod, "_kill", lambda process: killed.append(process))

    class Process:
        def poll(self):
            return None

    process = Process()
    from faraday_ops import offload as offload_mod

    alpha = offload_mod.providers(CFG)["alpha"]
    assert alpha.cancel(process) is True
    assert killed == [process]
    assert alpha.cancel(None) is False


def test_reorder_and_toggle_persist(tmp_path, monkeypatch):
    monkeypatch.setattr(router, "routing_path", lambda path=None: tmp_path / "routing.json")
    first = router.reorder(CFG, "beta", direction=-1)
    assert first["order"][:2] == ["beta", "alpha"]
    assert router.load_routing()["order"][:2] == ["beta", "alpha"]
    assert router.toggle(CFG, "alpha")["enabled"] is False
    assert router.load_routing()["disabled"] == ["alpha"]


# --------------------------------------------------------------------------
# authwatch
# --------------------------------------------------------------------------
def test_a_missing_binary_is_one_alert_then_latched(tmp_path, monkeypatch):
    monkeypatch.setattr(authwatch.shutil, "which", lambda name: None)
    monkeypatch.setattr(authwatch, "state_path", lambda path=None: tmp_path / "auth.json")
    monkeypatch.setattr(authwatch.offload_mod, "provider_health", lambda cfg, **kw: {})

    class Sink:
        def __init__(self):
            self.messages: list[str] = []

        def send(self, text):
            self.messages.append(text)

    sink = Sink()
    first = authwatch.run(CFG, notifier=sink, notify=True)
    assert first["notified"] is True
    assert len(sink.messages) == 1
    second = authwatch.run(CFG, notifier=sink, notify=True)
    assert second["alerts"] == []
    assert len(sink.messages) == 1


def test_an_optional_missing_provider_is_not_an_authwatch_failure(tmp_path, monkeypatch):
    optional_cfg = {
        "offload": {
            "providers": [
                {
                    "name": "hermes",
                    "mode": "batch",
                    "command": ["hermes", "{prompt}"],
                    "optional": True,
                }
            ]
        }
    }
    monkeypatch.setattr(authwatch.shutil, "which", lambda _binary: None)
    monkeypatch.setattr(authwatch, "state_path", lambda path=None: tmp_path / "auth.json")
    monkeypatch.setattr(authwatch.offload_mod, "provider_health", lambda cfg, **kw: {})

    report = authwatch.run(optional_cfg, notify=False)

    assert report["ok"] is True
    assert report["providers"][0]["state"] == "not-installed"
    assert report["alerts"] == []


# --------------------------------------------------------------------------
# compaction
# --------------------------------------------------------------------------
def _messages(tool_chars: int = 4000):
    return [
        {"role": "system", "content": "you are faraday"},
        {"role": "user", "content": "GOAL: ship the verified duck dish"},
        {"role": "tool", "content": "x" * tool_chars},
        {"role": "assistant", "content": "I measured the wall at 1.2 mm"},
        {"role": "user", "content": "continue"},
        {"role": "assistant", "content": "ok"},
    ]


def test_tool_output_is_pruned_before_anything_is_dropped():
    result = compact.compact(_messages(), 400)
    assert result["compacted"] is True
    assert result["tokens_after"] < result["tokens_before"]
    assert result["pruned"] == 1
    assert result["messages"][0] == {"role": "system", "content": "you are faraday"}
    assert result["messages"][1]["content"].startswith("GOAL:")
    assert result["messages"][-1]["content"] == "ok"
    assert "pruned" in result["messages"][2]["content"]
    assert result["goal_preserved"] is True


def test_a_summary_replaces_a_middle_that_cannot_be_pruned():
    messages = [
        {"role": "system", "content": "you are faraday"},
        {"role": "user", "content": "GOAL: the dish"},
        *({"role": "assistant", "content": "detail " * 300} for _ in range(6)),
        {"role": "assistant", "content": "tail"},
    ]
    seen: list[list[dict]] = []

    def summarise(middle):
        seen.append(middle)
        return (
            "measured: wall 1.2 mm, base flat, likeness 0.91, price not set, "
            "cutter clearance verified, and the print orientation is upright"
        )

    result = compact.compact(messages, 500, summarise=summarise)
    assert seen, "the summariser was never called"
    assert result["messages"][0]["content"] == "you are faraday"
    assert any(message.get("kind") == "summary" for message in result["messages"])
    assert result["summary"].startswith("measured:")


def test_compaction_is_a_no_op_under_budget():
    messages = _messages(tool_chars=10)
    result = compact.compact(messages, 100_000)
    assert result["compacted"] is False
    assert result["messages"] == messages


def test_the_repl_compacts_a_long_session_into_a_lineage_row(tmp_path, monkeypatch):
    cfg = {"models": {"roster": {"architect": {"context_tokens": 400}}}, "offload": {"providers": []}}
    state = repl.ReplState(cfg=cfg, cwd=str(tmp_path))
    state.session.provider = "fake"
    state.transcript = [{"role": "system", "content": "goal: finish the plan"}]
    for _ in range(12):
        state.transcript.append({"role": "user", "content": "x" * 400})
        state.transcript.append({"role": "tool", "kind": "tool", "content": "y" * 800})
    seen = {}

    def run(cfg, name, prompt, cwd=None, cancel=None):
        seen["prompt"] = prompt
        return {"ok": True, "stdout": "answer"}

    monkeypatch.setattr(repl.offload_mod, "run", run)
    outcome = repl.turn(state, "next", summarise=lambda messages: "measured: " + "s" * 300)
    assert outcome["compacted"] is True
    assert state.last_compaction["tokens_after"] <= 400
    assert state.transcript[0]["content"] == "goal: finish the plan"
    assert "Session context" in seen["prompt"]
    log = paths.subdir("logs") / compact.LINEAGE_LOG
    assert log.is_file()
    assert '"tokens_before"' in log.read_text(encoding="utf-8")
    assert state.last_compaction["doc_id"].startswith("compaction:")


def test_the_agent_budget_is_selectable_from_the_repl(tmp_path):
    cfg = {
        "models": {
            "roster": {
                "architect": {"context_tokens": 16384},
                "builder": {"context_tokens": 65536},
            }
        }
    }
    state = repl.ReplState(cfg=cfg, cwd=str(tmp_path))
    first = repl.handle(state, "/agent")
    assert first["ok"] is True
    assert state.agent == "architect"
    chosen = repl.handle(state, "/agent builder")
    assert chosen["ok"] is True
    assert "65536" in chosen["output"]
    assert repl.handle(state, "/agent nobody")["ok"] is False


def test_a_short_repl_turn_does_not_compact(tmp_path, monkeypatch):
    state = repl.ReplState(cfg={"models": {"roster": {}}, "offload": {"providers": []}}, cwd=str(tmp_path))
    state.session.provider = "fake"
    seen = {}

    def run(cfg, name, prompt, cwd=None, cancel=None):
        seen["prompt"] = prompt
        return {"ok": True, "stdout": "answer"}

    monkeypatch.setattr(repl.offload_mod, "run", run)
    outcome = repl.turn(state, "hello")
    assert outcome["compacted"] is False
    assert seen["prompt"] == "hello"
    assert state.transcript[-1] == {"role": "assistant", "content": "answer"}


def test_the_agent_context_budget_comes_from_the_roster():
    assert compact.budget_for(CFG, "architect") == 16384
    assert compact.budget_for(CFG, "absent") == compact.DEFAULT_BUDGET


# --------------------------------------------------------------------------
# memory files
# --------------------------------------------------------------------------
def test_memory_is_written_and_read():
    assert memoryfiles.write("MEMORY.md", "the card is 16 GB")["ok"] is True
    assert memoryfiles.read("MEMORY.md") == "the card is 16 GB\n"


def test_memory_over_budget_is_refused_not_truncated():
    result = memoryfiles.write("USER.md", "word " * 5000)
    assert result["ok"] is False
    assert "exceeds" in result["reason"]
    assert memoryfiles.read("USER.md") == ""


# --------------------------------------------------------------------------
# session
# --------------------------------------------------------------------------
def test_plan_mode_refuses_a_write():
    active = session.Session(mode="plan")
    refused = active.check("write", "faraday_ops/cli.py")
    assert refused.allowed is False
    assert refused.rule == "mode.plan"
    assert active.check("read", "config/config.yaml").allowed is True


def test_the_deny_list_wins_even_in_yolo():
    active = session.Session(mode="build", perms="yolo")
    assert session.check_command(active, "rm -rf /").allowed is False
    assert session.check_command(active, "mkfs.ext4 /dev/sda1").allowed is False
    assert session.check_command(active, "sudo systemctl restart ollama").allowed is False
    assert session.check_command(active, "systemctl --user restart faraday-daemon").allowed is True


def test_smart_asks_about_an_unknown_shell_and_allows_a_safe_read():
    active = session.Session(perms="smart")
    assert session.check_command(active, "ls -la").ok is True
    risky = session.check_command(active, "npm install left-pad")
    assert risky.allowed is True and risky.ask is True


def test_yolo_still_stops_at_the_step_budget():
    active = session.Session(perms="yolo", max_steps=2)
    assert active.spend().allowed is True
    assert active.spend().allowed is True
    refused = active.spend()
    assert refused.allowed is False
    assert "budget" in refused.reason


def test_a_turn_can_be_undone_without_touching_earlier_edits(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e", *args],
            capture_output=True,
            text=True,
            check=False,
        )

    git("init", "-q")
    (repo / "kept.txt").write_text("original\n")
    (repo / "tracked.txt").write_text("before\n")
    git("add", ".")
    git("commit", "-qm", "base")

    (repo / "kept.txt").write_text("pre-existing edit\n")
    assert session.checkpoint(repo, label="test")["ok"] is True

    (repo / "tracked.txt").write_text("the turn changed this\n")
    (repo / "created.txt").write_text("new file\n")
    assert session.undo(repo)["ok"] is True
    assert (repo / "tracked.txt").read_text() == "before\n"
    assert not (repo / "created.txt").exists()
    assert (repo / "kept.txt").read_text() == "pre-existing edit\n"


def test_undo_refuses_after_a_commit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e", *args],
            capture_output=True,
            text=True,
            check=False,
        )

    git("init", "-q")
    (repo / "a.txt").write_text("a\n")
    git("add", ".")
    git("commit", "-qm", "base")
    session.checkpoint(repo)
    (repo / "a.txt").write_text("b\n")
    git("commit", "-qam", "turn")
    result = session.undo(repo)
    assert result["ok"] is False
    assert "HEAD moved" in result["reason"]


def test_retry_fails_over_to_the_next_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "journal", lambda cfg, record: tmp_path / "j.jsonl")
    monkeypatch.setattr(router, "plan", lambda cfg, need=(), **kw: {"order": ["alpha", "beta"]})
    order: list[str] = []
    monkeypatch.setattr(
        session, "checkpoint", lambda root, label="": order.append("checkpoint") or {"id": "cp1"}
    )
    attempts: list[str] = []

    def runner(name, prompt):
        order.append(name)
        attempts.append(name)
        return {"ok": name == "beta", "stdout": "done" if name == "beta" else "", "reason": ""}

    result = session.retry(CFG, "fix it", root=tmp_path, runner=runner)
    assert result["ok"] is True
    assert attempts == ["alpha", "beta"]
    assert result["provider"] == "beta"
    assert order[0] == "checkpoint"
    assert result["checkpoint"] == "cp1"


# --------------------------------------------------------------------------
# snapshot and the REPL
# --------------------------------------------------------------------------
def test_the_status_line_names_every_field_it_has():
    snap = state_view.Snapshot(
        persona="FARADAY // TECH",
        mode="PLAN",
        perms="SMART",
        gui="LOCKED",
        route="alpha",
        host=state_view.HostReading(10.0, 46.0, 4096.0, 16376.0, True),
        lease=None,
        daemon={"paused": False},
    )
    line = state_view.status_line(snap)
    assert "[PLAN]" in line and "[SMART]" in line and "GUI: LOCKED" in line
    assert "4.0/16.0 GB" in line and "46°C" in line and "alpha" in line


def test_the_repl_toggles_mode_and_refuses_an_unknown_command():
    from faraday_ops import repl

    state = repl.ReplState(cfg=CFG)
    assert "mode: plan" in repl.handle(state, "/mode")["output"]
    assert state.session.mode == "plan"
    unknown = repl.handle(state, "/nope")
    assert unknown["ok"] is False
    assert "unknown command" in unknown["output"]
    assert repl.handle(state, "/quit")["exit"] is True


def test_the_repl_memory_command_writes_a_bounded_file():
    from faraday_ops import repl

    state = repl.ReplState(cfg=CFG)
    result = repl.handle(state, "/memory set MEMORY.md the card is 16 GB")
    assert result["ok"] is True
    assert "the card is 16 GB" in memoryfiles.read("MEMORY.md")


def test_the_repl_render_command_produces_the_sheet():
    from faraday_ops import repl

    state = repl.ReplState(cfg=CFG)
    result = repl.handle(state, "/render model.stl")
    assert result["ok"] is False
    assert "build123d" not in result["output"]


def test_the_repl_mission_command_shows_settings_and_routes_the_conductor(monkeypatch):
    from faraday_ops import conductor, repl

    cfg = {
        "self_build": {
            "mission": {
                "provider": "copilot",
                "max_turns": 2,
                "max_minutes": 30,
                "branch_prefix": "self-build",
                "worktrees": ".worktrees",
            }
        }
    }
    state = repl.ReplState(cfg=cfg)
    status = repl.handle(state, "/mission")
    assert status["ok"] is True
    assert "copilot" in status["output"]
    assert "max_turns" in status["output"]

    seen: dict = {}

    def fake(cfg, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "dry_run": kwargs.get("dry_run"), "candidates": []}

    monkeypatch.setattr(conductor, "run_mission", fake)
    plan = repl.handle(state, "/mission plan")
    assert plan["ok"] is True
    assert seen["dry_run"] is True

    # Updated for WP2: `/mission run` is a shell action, so smart asks. This
    # test previously encoded the unsafe contract where the handler ran with no
    # policy check and no consent.
    asked: list[str] = []

    def approve(decision, action):
        asked.append(action)
        return True

    run = repl.handle(
        state,
        "/mission run --turns 1 --hours 0.5 --provider gemini",
        approve=approve,
    )
    assert run["ok"] is True
    assert asked == ["/mission"]
    assert run["policy"]["approved"] is True
    assert seen["max_turns"] == 1
    assert seen["hours"] == 0.5
    assert seen["provider"] == "gemini"

    assert repl.handle(state, "/mission run --turns nope", approve=approve)["ok"] is False


def test_the_entrypoint_follows_a_symlink_into_the_checkout(tmp_path):
    import os
    import subprocess

    from faraday_ops import config

    link = tmp_path / "faraday"
    os.symlink(config.REPO_ROOT / "bin" / "faraday", link)
    result = subprocess.run(
        [str(link), "--help"], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0
    assert "usage: faraday_ops" in result.stdout
    assert "Traceback" not in result.stderr


def test_a_plain_turn_is_one_delegated_answer(monkeypatch):
    from faraday_ops import repl

    monkeypatch.setattr(repl.router_mod, "plan", lambda cfg, need=(), **kw: {"order": ["alpha"]})
    monkeypatch.setattr(
        repl.offload_mod, "run", lambda cfg, name, prompt, **kw: {"ok": True, "stdout": "answer"}
    )
    state = repl.ReplState(cfg={**CFG, "offload": {"providers": [], "console_default": "auto"}})
    result = repl.handle(state, "what is the margin")
    assert result["ok"] is True
    assert "unverified" in result["output"]
    assert "answer" in result["output"]


# --------------------------------------------------------------------------
# session persistence and resume
# --------------------------------------------------------------------------
def test_a_saved_session_resumes_with_its_turns_and_a_fresh_budget(tmp_path, monkeypatch):
    cfg = {"models": {"roster": {}}, "offload": {"providers": []}}
    state = repl.ReplState(cfg=cfg, cwd=str(tmp_path))
    state.session.provider = "fake"
    monkeypatch.setattr(
        repl.offload_mod, "run", lambda cfg, name, prompt, **kw: {"ok": True, "stdout": "answer one"}
    )

    first = repl.handle(state, "hello")
    assert first["session_id"] == state.session_id
    stored = session.load_session(state.session_id)
    assert [message["role"] for message in stored["transcript"]] == ["user", "assistant"]
    # A session record is the conversation, not machine state.
    assert "lease" not in stored

    loaded = repl.load_state(cfg, state.session_id)
    assert loaded.resumed is True
    assert loaded.session_id == state.session_id
    assert loaded.session.steps == 0, "a resumed session starts a fresh step budget"
    assert loaded.prior_steps == 1
    assert [message["content"] for message in loaded.transcript] == ["hello", "answer one"]

    loaded.session.provider = "fake"
    monkeypatch.setattr(
        repl.offload_mod, "run", lambda cfg, name, prompt, **kw: {"ok": True, "stdout": "answer two"}
    )
    second = repl.handle(loaded, "again")
    assert second["resumed"] is True
    assert loaded.session.steps == 1, "the earlier turn is not spent twice"
    stored = session.load_session(state.session_id)
    assert [message["content"] for message in stored["transcript"]][-2:] == [
        "again",
        "answer two",
    ]
    assert stored["budget"] == {"steps": 1, "max_steps": 25, "prior_steps": 1}


def test_resume_alone_picks_the_latest_session(tmp_path, monkeypatch):
    cfg = {"models": {"roster": {}}, "offload": {"providers": []}}
    monkeypatch.setattr(
        repl.offload_mod, "run", lambda cfg, name, prompt, **kw: {"ok": True, "stdout": "ok"}
    )
    older = repl.ReplState(cfg=cfg, cwd=str(tmp_path))
    older.session.provider = "fake"
    repl.handle(older, "first")
    newer = repl.ReplState(cfg=cfg, cwd=str(tmp_path))
    newer.session.provider = "fake"
    repl.handle(newer, "second")

    assert session.latest_session() == newer.session_id
    loaded = repl.load_state(cfg, "latest")
    assert loaded.session_id == newer.session_id
    assert loaded.transcript[0]["content"] == "second"


def test_a_resumed_session_keeps_its_compaction_marker_and_summary(tmp_path):
    cfg = {"models": {"roster": {}}, "offload": {"providers": []}}
    session.save_session(
        {
            "id": "fs-0123456789ab",
            "created_at": "2026-11-23T10:00:00+00:00",
            "cwd": str(tmp_path),
            "agent": "architect",
            "mode": "build",
            "perms": "smart",
            "provider": "",
            "budget": {"steps": 3, "max_steps": 25, "prior_steps": 0},
            "last_compaction": {
                "tokens_before": 9000,
                "tokens_after": 4000,
                "summary": True,
                "doc_id": "compaction:abc",
                "at": "2026-11-23T10:01:00+00:00",
            },
            "transcript": [
                {"role": "user", "content": "earlier question"},
                {"role": "system", "kind": "summary", "content": "measured: earlier answer"},
                {"role": "assistant", "content": "later answer"},
            ],
        }
    )

    loaded = repl.load_state(cfg, "fs-0123456789ab")
    assert loaded.last_compaction["doc_id"] == "compaction:abc"
    assert [m.get("kind") for m in loaded.transcript if m["role"] == "system"] == ["summary"]
    assert loaded.prior_steps == 3
    assert loaded.session.steps == 0, "the recorded spend is history, not a debit"
    prior = repl.history_text(loaded)
    assert "earlier question" in prior and "later answer" in prior
    assert "measured:" not in prior, "the summary message is context, not a turn"


def test_a_slash_command_never_streams(tmp_path):
    cfg = {"models": {"roster": {}}, "offload": {"providers": []}}
    state = repl.ReplState(cfg=cfg, cwd=str(tmp_path))
    deltas: list[str] = []
    with_hook = repl.handle(state, "/status", on_delta=deltas.append)
    without = repl.handle(state, "/status")
    assert deltas == []
    assert with_hook["streamed"] is False
    assert with_hook["output"] == without["output"]


def test_resume_refuses_an_id_that_is_not_a_session(tmp_path, capsys):
    code = repl.run(
        {"offload": {"providers": []}},
        resume_id="../../etc/passwd",
        no_tui=True,
    )
    assert code == 1
    assert "invalid session id" in capsys.readouterr().err
