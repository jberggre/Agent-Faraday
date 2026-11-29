"""After a restart, every always-on service is up, or the owner is told which one is not."""
from __future__ import annotations

import json
import subprocess

from faraday_ops import bootcheck

LIST = (
    "faraday-control.service enabled enabled\n"
    "faraday-daemon.service enabled enabled\n"
    "faraday-check.service linked enabled\n"
    "faraday-check.timer enabled enabled\n"
    "faraday-backup.service linked enabled\n"
    "faraday-backup.timer enabled enabled\n"
)


class FakeSystemctl:
    """A scripted `systemctl --user`: states per unit, restarts that may or may not work."""

    def __init__(self, states, heals=()):
        self.states = dict(states)
        self.heals = set(heals)
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        verb = argv[2] if len(argv) > 2 else ""
        if verb == "list-unit-files":
            return subprocess.CompletedProcess(argv, 0, LIST, "")
        if verb == "is-active":
            state = self.states.get(argv[3], "inactive")
            return subprocess.CompletedProcess(argv, 0 if state == "active" else 3, state + "\n", "")
        if verb == "restart":
            if argv[3] in self.heals:
                self.states[argv[3]] = "active"
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _run(tmp_path, states, **kwargs):
    systemctl = FakeSystemctl(states, kwargs.pop("heals", ()))
    cfg = {"data_dir": str(tmp_path / "d")}
    ollama_ok = kwargs.pop("ollama_ok", True)
    gpu_ok = kwargs.pop("gpu_ok", True)
    report = bootcheck.run(
        cfg,
        runner=systemctl,
        sleeper=lambda _s: None,
        ollama=lambda: ollama_ok,
        gpu=lambda: gpu_ok,
        state_path=tmp_path / "bootcheck.json",
        wait_s=kwargs.pop("wait_s", 30),
        **kwargs,
    )
    return report, systemctl


def test_the_expected_units_are_the_enabled_services_without_a_timer(tmp_path):
    services, timers = bootcheck.expected_units(FakeSystemctl({}))
    assert services == ["faraday-control.service", "faraday-daemon.service"]
    assert timers == ["faraday-backup.timer", "faraday-check.timer"]


def test_everything_up_is_ok_and_writes_a_report(tmp_path):
    states = {
        "faraday-control.service": "active", "faraday-daemon.service": "active",
        "faraday-check.timer": "active", "faraday-backup.timer": "active",
    }
    report, _ = _run(tmp_path, states)
    assert report["ok"] is True and report["problems"] == []
    saved = json.loads((tmp_path / "bootcheck.json").read_text())
    assert saved["ok"] is True and saved["checked_at"]


def test_a_down_service_is_restarted_and_counted_as_healed(tmp_path):
    states = {
        "faraday-control.service": "active", "faraday-daemon.service": "failed",
        "faraday-check.timer": "active", "faraday-backup.timer": "active",
    }
    report, systemctl = _run(tmp_path, states, heals={"faraday-daemon.service"})
    assert report["ok"] is True
    entry = next(u for u in report["units"] if u["name"] == "faraday-daemon.service")
    assert entry["restarted"] is True and entry["state"] == "active"
    assert ["systemctl", "--user", "restart", "faraday-daemon.service"] in systemctl.calls


def test_a_service_that_will_not_start_is_a_problem_and_is_tried_twice_only(tmp_path):
    states = {
        "faraday-control.service": "active", "faraday-daemon.service": "failed",
        "faraday-check.timer": "active", "faraday-backup.timer": "active",
    }
    report, systemctl = _run(tmp_path, states)
    assert report["ok"] is False
    assert any("faraday-daemon.service" in p for p in report["problems"])
    assert systemctl.calls.count(["systemctl", "--user", "restart", "faraday-daemon.service"]) == 2


def test_no_restart_mode_only_reports(tmp_path):
    states = {"faraday-control.service": "active", "faraday-daemon.service": "failed",
              "faraday-check.timer": "active", "faraday-backup.timer": "active"}
    report, systemctl = _run(tmp_path, states, restart=False)
    assert report["ok"] is False
    assert not [c for c in systemctl.calls if c[2] == "restart"]


def test_a_timer_that_is_not_active_is_a_problem(tmp_path):
    states = {"faraday-control.service": "active", "faraday-daemon.service": "active",
              "faraday-check.timer": "inactive", "faraday-backup.timer": "active"}
    report, _ = _run(tmp_path, states, heals={"faraday-check.timer"})
    assert report["ok"] is True  # a timer is restarted the same way


def test_a_silent_model_server_and_an_unreadable_gpu_are_reported_not_fatal_to_the_rest(tmp_path):
    states = {"faraday-control.service": "active", "faraday-daemon.service": "active",
              "faraday-check.timer": "active", "faraday-backup.timer": "active"}
    report, _ = _run(tmp_path, states, ollama_ok=False, gpu_ok=False)
    assert report["ok"] is False
    joined = " ".join(report["problems"])
    assert "model server" in joined and "GPU" in joined


def test_a_problem_raises_one_owner_item_that_is_not_duplicated(tmp_path):
    from faraday_ops import needs_owner

    cfg = {"data_dir": str(tmp_path / "d")}
    states = {"faraday-control.service": "active", "faraday-daemon.service": "failed",
              "faraday-check.timer": "active", "faraday-backup.timer": "active"}
    for _ in range(2):
        bootcheck.run(cfg, runner=FakeSystemctl(states), sleeper=lambda _s: None,
                      ollama=lambda: True, gpu=lambda: True, state_path=tmp_path / "b.json", wait_s=0)
    items = [i for i in needs_owner.open_items(cfg) if i.get("source") == "bootcheck"]
    assert len(items) == 1


def test_it_waits_for_slow_units_before_restarting_anything(tmp_path):
    sequence = iter(["activating", "activating", "active"])
    states = {"faraday-control.service": "active", "faraday-check.timer": "active",
              "faraday-backup.timer": "active"}
    systemctl = FakeSystemctl(states)
    real = systemctl.__call__

    def slow(argv):
        if argv[2:4] == ["is-active", "faraday-daemon.service"]:
            state = next(sequence, "active")
            return subprocess.CompletedProcess(argv, 0 if state == "active" else 3, state + "\n", "")
        return real(argv)

    report = bootcheck.run({"data_dir": str(tmp_path / "d")}, runner=slow, sleeper=lambda _s: None,
                           ollama=lambda: True, gpu=lambda: True, state_path=tmp_path / "b.json", wait_s=60)
    assert report["ok"] is True
    entry = next(u for u in report["units"] if u["name"] == "faraday-daemon.service")
    assert entry["restarted"] is False


def test_the_boot_check_does_not_wait_for_itself(tmp_path):
    class WithSelf(FakeSystemctl):
        def __call__(self, argv):
            if len(argv) > 2 and argv[2] == "list-unit-files":
                return subprocess.CompletedProcess(argv, 0, LIST + "faraday-bootcheck.service enabled enabled\n", "")
            return super().__call__(argv)

    services, _ = bootcheck.expected_units(WithSelf({}))
    assert "faraday-bootcheck.service" not in services


# -- `faraday ok`: one command, a plain verdict ---------------------------------------
def _ok(tmp_path, states, **kw):
    ollama_ok = kw.pop("ollama_ok", True)
    return bootcheck.all_good(
        {"data_dir": str(tmp_path / "d")},
        runner=FakeSystemctl(states, kw.pop("heals", ())),
        sleeper=lambda _s: None,
        ollama=lambda: ollama_ok,
        gpu=lambda: kw.pop("gpu_ok", True),
        state_path=tmp_path / "b.json",
        gpu_minutes_left=kw.pop("minutes", 120),
        campaign_running=kw.pop("campaign", False),
        wait_s=0,
        **kw,
    )


UP = {"faraday-control.service": "active", "faraday-daemon.service": "active",
      "faraday-check.timer": "active", "faraday-backup.timer": "active"}


def test_ok_says_all_good_when_everything_is_up(tmp_path):
    result = _ok(tmp_path, UP)
    assert result["ok"] is True
    text = "\n".join(result["lines"])
    assert "ALL GOOD" in text and "4 of 4" in text and "120 minutes" in text


def test_ok_names_each_problem_and_a_fix(tmp_path):
    down = {**UP, "faraday-daemon.service": "failed"}
    result = _ok(tmp_path, down, ollama_ok=False)
    text = "\n".join(result["lines"])
    assert result["ok"] is False and "NOT ALL GOOD" in text
    assert "faraday-daemon.service" in text and "ollama" in text


def test_ok_restarts_what_it_can_and_still_says_so(tmp_path):
    down = {**UP, "faraday-daemon.service": "failed"}
    result = _ok(tmp_path, down, heals={"faraday-daemon.service"})
    assert result["ok"] is True
    assert "restarted" in "\n".join(result["lines"])


def test_ok_lists_what_needs_the_owner_and_the_gpu_state(tmp_path):
    from faraday_ops import needs_owner

    cfg = {"data_dir": str(tmp_path / "d")}
    needs_owner.record(cfg, title="Allow copilot once", detail="in the App", kind="decision", source="campaign")
    result = _ok(tmp_path, UP, minutes=0)
    text = "\n".join(result["lines"])
    assert "Allow copilot once" in text
    assert "0 minutes" in text and "resets" in text
    assert result["ok"] is True  # a waiting decision is not a failure


def test_ok_reports_whether_the_campaign_is_running(tmp_path, monkeypatch):
    # The public build has no campaign script; the line only appears where one exists.
    script = tmp_path / "campaign_cycle.sh"
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr(bootcheck, "CAMPAIGN_SCRIPT", script)
    assert "running" in "\n".join(_ok(tmp_path, UP, campaign=True)["lines"]).lower()
    assert "faraday ok --campaign" in "\n".join(_ok(tmp_path, UP, campaign=False)["lines"])


def test_ok_says_nothing_about_a_campaign_where_there_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(bootcheck, "CAMPAIGN_SCRIPT", tmp_path / "missing.sh")
    assert "campaign" not in "\n".join(_ok(tmp_path, UP)["lines"]).lower()
