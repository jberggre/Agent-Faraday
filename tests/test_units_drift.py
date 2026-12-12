"""The supervision layer's two promises: render is stable, drift is named.

File drift is pure, so most of this needs no manager. The last two tests run the
real CLI against an isolated `FARADAY_HOME` and a stand-in `systemctl`, which is
how the exit-code contract is checked where a user bus may not exist.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import config, units


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


def test_seeded_units_name_this_checkout_not_a_hard_coded_home(tmp_path):
    target = tmp_path / "daemons.json"
    units.seed(target)
    stored = json.loads(target.read_text(encoding="utf-8"))
    assert {entry["cwd"] for entry in stored["daemons"]} == {str(config.REPO_ROOT)}


def _spec(**overrides):
    payload = {
        "name": "worker",
        "command": ["/usr/bin/python", "-m", "faraday_ops", "check"],
        "cadence": {"tier": "daily_light", "at": "04:15"},
        "gpu_policy": "cpu_only",
    }
    payload.update(overrides)
    return units.parse_daemon(payload)


class Manager:
    """A user manager that answers `show`, and records every mutation."""

    def __init__(self, *, available: bool = True):
        self.calls: list[list[str]] = []
        self.file_state: dict[str, str] = {}
        self.active: dict[str, str] = {}
        self.available = available

    def __call__(self, argv):
        self.calls.append(list(argv))
        if "show-environment" in argv:
            if not self.available:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "show" in argv:
            unit = argv[argv.index("show") + 1]
            state = (
                f"UnitFileState={self.file_state.get(unit, 'disabled')}\n"
                f"ActiveState={self.active.get(unit, 'inactive')}\n"
            )
            return subprocess.CompletedProcess(argv, 0, state, "")
        verb = argv[-2] if len(argv) >= 2 else ""
        unit = argv[-1] if argv else ""
        if verb == "enable":
            self.file_state[unit] = "enabled"
        elif verb == "disable":
            self.file_state[unit] = "disabled"
        elif verb in ("start", "restart"):
            self.active[unit] = "active"
        elif verb == "stop":
            self.active[unit] = "inactive"
        return subprocess.CompletedProcess(argv, 0, "", "")

    def verbs(self) -> list[str]:
        """Mutations only; `show` is how the layer reads state."""
        out: list[str] = []
        for argv in self.calls:
            if "show-environment" in argv:
                continue
            if "show" in argv or "daemon-reload" in argv:
                continue
            out.append(argv[-2] if len(argv) >= 2 else "")
        return out


def _ready(tmp_path, specs, **spec_overrides):
    directory = tmp_path / "units"
    manager = Manager()
    specs = list(specs)
    units.apply(specs, unit_dir=directory, run=False)
    for spec in specs:
        unit = units.managed_unit(spec)
        manager.file_state[unit] = "enabled" if spec.enabled else "disabled"
        if spec.enabled:
            manager.active[unit] = "active"
    return directory, manager


# --------------------------------------------------------------------------
# Rendering and applying
# --------------------------------------------------------------------------
def test_rendering_the_same_declaration_is_byte_identical():
    specs = [_spec(), _spec(name="other", command=["/bin/true"])]
    first = units.expected_files(specs)
    second = units.expected_files(specs)
    assert first == second
    assert [first[name] for name in sorted(first)] == [second[name] for name in sorted(second)]


def test_an_unchanged_apply_writes_nothing_and_restarts_nothing(tmp_path):
    directory = tmp_path / "units"
    manager = Manager()
    specs = [_spec(cadence={"tier": "continuous"})]
    units.apply(specs, unit_dir=directory, runner=manager)
    stamps = {name: path.stat().st_mtime_ns for name, path in
              ((path.name, path) for path in directory.iterdir())}
    manager.calls.clear()
    report = units.apply(specs, unit_dir=directory, reconcile=True, runner=manager)
    assert report.written == ()
    assert report.reloaded is False
    assert report.restarted == ()
    assert manager.verbs() == []
    assert {path.name: path.stat().st_mtime_ns for path in directory.iterdir()} == stamps


def test_apply_disables_a_unit_the_declaration_retired(tmp_path):
    directory = tmp_path / "units"
    manager = Manager()
    live = _spec(cadence={"tier": "continuous"})
    units.apply([live], unit_dir=directory, runner=manager)
    assert manager.file_state["faraday-worker.service"] == "enabled"

    retired = _spec(cadence={"tier": "continuous"}, enabled=False)
    manager.calls.clear()
    report = units.apply([retired], unit_dir=directory, reconcile=True, runner=manager)
    assert report.written == (), "enabled is policy, not unit body"
    assert report.disabled == ("faraday-worker.service",)
    assert manager.file_state["faraday-worker.service"] == "disabled"
    assert "restart" not in manager.verbs()


def test_a_plain_apply_leaves_a_retired_unit_enabled_until_reconcile(tmp_path):
    directory = tmp_path / "units"
    manager = Manager()
    live = _spec(cadence={"tier": "continuous"})
    units.apply([live], unit_dir=directory, runner=manager)
    manager.calls.clear()
    units.apply([_spec(cadence={"tier": "continuous"}, enabled=False)],
                unit_dir=directory, runner=manager)
    assert manager.calls == []
    assert manager.file_state["faraday-worker.service"] == "enabled"


def test_a_disabled_unit_is_not_started_or_restarted(tmp_path):
    directory = tmp_path / "units"
    manager = Manager()
    spec = _spec(cadence={"tier": "continuous"}, enabled=False)
    units.apply([spec], unit_dir=directory, runner=manager)
    assert "start" not in manager.verbs()
    manager.active["faraday-worker.service"] = "active"

    changed = _spec(cadence={"tier": "continuous"}, enabled=False, description="edited")
    manager.calls.clear()
    report = units.apply([changed], unit_dir=directory, reconcile=True, runner=manager)
    assert report.written == ("faraday-worker.service",)
    assert report.restarted == ()
    assert "restart" not in manager.verbs()


# --------------------------------------------------------------------------
# Drift classes
# --------------------------------------------------------------------------
def test_drift_is_clean_when_files_and_manager_agree(tmp_path):
    directory, manager = _ready(tmp_path, [_spec()])
    report = units.drift([_spec()], unit_dir=directory, check_manager=True, runner=manager)
    assert report["ok"] is True
    assert report["missing"] == [] and report["stale"] == []
    assert report["enabled_mismatch"] == [] and report["not_running"] == []
    assert report["systemd"] == {"checked": True, "available": True, "detail": ""}


def test_drift_names_a_shipped_unit_that_ships_without_a_declaration(tmp_path):
    """A shipped, undeclared, unlinked unit is genuine drift.

    The file exists in deploy/systemd and nothing links it, so the owner cannot
    start it and nothing explains why. That is different from a unit the
    declaration marks `enabled: false` (next test).
    """
    directory, manager = _ready(tmp_path, [_spec()])
    user = tmp_path / "systemd-user"
    user.mkdir()
    (user / "faraday-worker.service").symlink_to(directory / "faraday-worker.service")
    (user / "faraday-worker.timer").symlink_to(directory / "faraday-worker.timer")
    shipped = tmp_path / "deploy"
    shipped.mkdir()
    (shipped / "faraday-worker.service").write_text("[Service]\n")
    (shipped / "faraday-worker.timer").write_text("[Timer]\n")
    (shipped / "faraday-nightshift.service").write_text("[Service]\n")

    report = units.drift(
        [_spec()],
        unit_dir=directory,
        user_dir=user,
        shipped_dir=shipped,
        check_manager=True,
        check_shipped=True,
        runner=manager,
    )
    assert report["ok"] is False
    assert report["shipped_unlinked"] == ["faraday-nightshift.service"]
    assert report["shipped"]["checked"] is True
    assert report["shipped"]["unlinked"] == ["faraday-nightshift.service"]
    assert report["shipped"]["deferred"] == []


def test_drift_lists_a_declared_disabled_unit_as_deferred_not_missing(tmp_path):
    """The four real units all ship; three are `enabled: false` on purpose.

    nightshift, telegram-control and worker ship in deploy/systemd, so calling
    them missing was a false claim about the file. The declaration is what makes
    their absence deliberate, so they get their own class and their own reason
    while the report stays clean.
    """
    disabled = _spec(
        name="nightshift",
        enabled=False,
        description="Faraday night shift (bounded no-commit planning pass)",
    )
    directory, manager = _ready(tmp_path, [disabled])
    user = tmp_path / "systemd-user"
    user.mkdir()
    shipped = tmp_path / "deploy"
    shipped.mkdir()
    (shipped / "faraday-nightshift.service").write_text("[Service]\n")

    report = units.drift(
        [disabled],
        unit_dir=directory,
        user_dir=user,
        shipped_dir=shipped,
        check_manager=True,
        check_shipped=True,
        runner=manager,
    )

    assert report["ok"] is True
    assert report["shipped_unlinked"] == []
    assert report["shipped"]["unlinked"] == []
    deferred = report["shipped"]["deferred"]
    assert [item["unit"] for item in deferred] == ["faraday-nightshift.service"]
    assert deferred[0]["enabled"] is False
    assert "enabled: false" in deferred[0]["reason"]
    assert "night shift" in deferred[0]["reason"]


def test_drift_names_missing_stale_and_orphaned_files(tmp_path):
    directory, manager = _ready(tmp_path, [_spec()])
    (directory / "faraday-worker.service").unlink()
    (directory / "faraday-worker.timer").write_text("[Timer]\nOnCalendar=wrong\n")
    (directory / "faraday-obsolete.service").write_text("[Service]\nExecStart=/bin/true\n")

    report = units.drift([_spec()], unit_dir=directory, check_manager=True, runner=manager)
    assert report["ok"] is False
    assert report["missing"] == ["faraday-worker.service"]
    assert report["stale"] == ["faraday-worker.timer"]
    assert "faraday-worker.timer" in report["detail"]
    assert "OnCalendar" in report["detail"]
    assert "`faraday units apply`" in report["detail"]
    assert "faraday-obsolete.service" in report["orphaned"]


def test_stale_unit_detail_does_not_report_unchanged_lines_after_a_removal(tmp_path):
    directory, _manager = _ready(
        tmp_path, [_spec(cadence={"tier": "continuous"})]
    )
    service = directory / "faraday-worker.service"
    service.write_text(
        service.read_text(encoding="utf-8").replace("RestartSec=15\n", ""),
        encoding="utf-8",
    )

    report = units.drift(
        [_spec(cadence={"tier": "continuous"})], unit_dir=directory
    )

    assert report["stale_details"] == [
        {"unit": "faraday-worker.service", "directives": ["RestartSec"]}
    ]


@pytest.mark.parametrize("file_state", ["enabled", "linked"])
def test_drift_names_a_retired_unit_the_manager_still_holds(tmp_path, file_state):
    directory, manager = _ready(tmp_path, [_spec(cadence={"tier": "continuous"})])
    retired = _spec(cadence={"tier": "continuous"}, enabled=False)
    manager.file_state["faraday-worker.service"] = file_state
    manager.active["faraday-worker.service"] = "inactive"

    report = units.drift([retired], unit_dir=directory, check_manager=True, runner=manager)
    assert report["ok"] is False
    assert report["enabled_mismatch"] == [
        {"unit": "faraday-worker.service", "file_state": file_state, "expected": "not installed"}
    ]
    assert report["not_running"] == [], "a retired unit is allowed to be stopped"


def test_drift_names_a_unit_that_should_be_running_but_is_not(tmp_path):
    directory, manager = _ready(tmp_path, [_spec(cadence={"tier": "continuous"})])
    manager.active["faraday-worker.service"] = "inactive"

    report = units.drift(
        [_spec(cadence={"tier": "continuous"})],
        unit_dir=directory,
        check_manager=True,
        runner=manager,
    )
    assert report["ok"] is False
    assert report["not_running"] == [
        {
            "unit": "faraday-worker.service",
            "active": "inactive",
            "failed": False,
            "reason": "not active",
        }
    ]


def test_drift_names_a_failed_unit_as_failed(tmp_path):
    directory, manager = _ready(tmp_path, [_spec(cadence={"tier": "continuous"})])
    manager.active["faraday-worker.service"] = "failed"
    report = units.drift(
        [_spec(cadence={"tier": "continuous"})],
        unit_dir=directory,
        check_manager=True,
        runner=manager,
    )
    assert report["not_running"][0]["failed"] is True
    assert report["not_running"][0]["reason"] == "failed"


def test_drift_names_a_timer_that_is_not_active(tmp_path):
    directory, manager = _ready(tmp_path, [_spec()])
    manager.active["faraday-worker.timer"] = "inactive"
    report = units.drift([_spec()], unit_dir=directory, check_manager=True, runner=manager)
    assert [item["unit"] for item in report["not_running"]] == ["faraday-worker.timer"]


def test_an_on_demand_unit_is_allowed_to_be_inactive(tmp_path):
    spec = _spec(cadence={"tier": "on_demand"}, enabled=True)
    directory, manager = _ready(tmp_path, [spec])
    manager.file_state["faraday-worker.service"] = "disabled"
    manager.active["faraday-worker.service"] = "inactive"
    report = units.drift([spec], unit_dir=directory, check_manager=True, runner=manager)
    assert report["ok"] is True


def test_drift_names_an_orphaned_manager_entry_and_ignores_foreign_links(tmp_path):
    directory, manager = _ready(tmp_path, [_spec()])
    user = tmp_path / "systemd-user"
    user.mkdir()
    (user / "faraday-ghost.service").symlink_to(directory / "faraday-ghost.service")
    foreign = tmp_path / "someone-else.service"
    foreign.write_text("[Service]\nExecStart=/bin/true\n")
    (user / "faraday-foreign.service").symlink_to(foreign)

    report = units.drift(
        [_spec()], unit_dir=directory, user_dir=user, check_manager=True, runner=manager
    )
    assert "faraday-ghost.service" in report["orphaned"]
    assert "faraday-foreign.service" not in report["orphaned"]


def test_an_unavailable_manager_is_a_reason_not_a_traceback(tmp_path):
    directory, _ = _ready(tmp_path, [_spec()])
    report = units.drift(
        [_spec()],
        unit_dir=directory,
        check_manager=True,
        runner=Manager(available=False),
    )
    assert report["ok"] is False
    assert report["systemd"]["available"] is False
    assert "unavailable" in report["reason"]


# --------------------------------------------------------------------------
# The CLI contract: exit 0 clean, 1 on drift
# --------------------------------------------------------------------------
FAKE_SYSTEMCTL = """#!{python}
import os, sys
args = sys.argv[1:]
if "show-environment" in args:
    sys.exit(0)
if "show" in args:
    print("UnitFileState=" + os.environ.get("FAKE_FILE_STATE", "enabled"))
    print("ActiveState=" + os.environ.get("FAKE_ACTIVE_STATE", "active"))
    sys.exit(0)
sys.exit(0)
"""


def _cli(home: Path, fake: Path, **env) -> subprocess.CompletedProcess:
    merged = {
        **os.environ,
        "FARADAY_HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "xdg"),
        "FARADAY_SYSTEMCTL": str(fake),
        **env,
    }
    return subprocess.run(
        [sys.executable, "-m", "faraday_ops", "daemon", "doctor", "--drift"],
        cwd=config.REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env=merged,
        check=False,
    )


def test_daemon_doctor_drift_exits_zero_when_clean_and_one_on_drift(tmp_path):
    home = tmp_path / "home"
    specs = [_spec(cadence={"tier": "continuous"})]
    units.save(specs, home / "daemons.json")
    units.apply(specs, unit_dir=home / "units", run=False)

    fake = tmp_path / "systemctl"
    fake.write_text(FAKE_SYSTEMCTL.format(python=sys.executable), encoding="utf-8")
    fake.chmod(0o755)

    clean = _cli(home, fake)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert json.loads(clean.stdout)["ok"] is True

    (home / "units" / "faraday-worker.service").unlink()
    drifted = _cli(home, fake)
    assert drifted.returncode == 1
    assert json.loads(drifted.stdout)["missing"] == ["faraday-worker.service"]


@pytest.mark.parametrize(
    "env, key",
    [
        ({"FAKE_FILE_STATE": "disabled"}, "enabled_mismatch"),
        ({"FAKE_ACTIVE_STATE": "failed"}, "not_running"),
    ],
)
def test_daemon_doctor_drift_exits_non_zero_for_manager_drift(tmp_path, env, key):
    home = tmp_path / "home"
    specs = [_spec(cadence={"tier": "continuous"})]
    units.save(specs, home / "daemons.json")
    units.apply(specs, unit_dir=home / "units", run=False)
    fake = tmp_path / "systemctl"
    fake.write_text(FAKE_SYSTEMCTL.format(python=sys.executable), encoding="utf-8")
    fake.chmod(0o755)

    result = _cli(home, fake, **env)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report[key]
    assert report["ok"] is False
