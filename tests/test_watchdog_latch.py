from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from faraday_ops.watchdog_latch import WatchdogLatch


class Delivering:
    delivers = True
    last_message_id = 731

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


class Silent:
    delivers = False

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_one_alert_and_one_recovery_survive_process_boundaries(tmp_path: Path) -> None:
    path = tmp_path / "watchdog-latch.json"
    notifier = Delivering()
    first = WatchdogLatch(path, notifier)
    alert = first.observe(False, "tunnel down")
    assert alert.changed is True
    assert alert.message_id == 731
    assert len(notifier.messages) == 1
    assert "alert" in notifier.messages[0]

    second_process = WatchdogLatch(path, notifier)
    assert second_process.observe(False, "tunnel still down").changed is False
    assert len(notifier.messages) == 1

    recovery = WatchdogLatch(path, notifier).observe(True, "tunnel active")
    assert recovery.changed is True
    assert recovery.delivered is True
    assert len(notifier.messages) == 2
    assert "recovered" in notifier.messages[1]

    again = WatchdogLatch(path, notifier).observe(True, "still active")
    assert again.changed is False
    assert len(notifier.messages) == 2


def test_a_message_that_only_printed_does_not_latch(tmp_path: Path) -> None:
    path = tmp_path / "watchdog-latch.json"
    notifier = Silent()
    assert WatchdogLatch(path, notifier).observe(False, "site down").delivered is False
    assert not path.exists()
    retry = WatchdogLatch(path, notifier).observe(False, "site down")
    assert retry.changed is True
    assert retry.delivered is False


def test_the_latch_deduplicates_across_actual_processes(tmp_path: Path) -> None:
    latch = tmp_path / "watchdog-latch.json"
    delivered = tmp_path / "delivered.txt"
    script = """
import json
import sys
from pathlib import Path
from faraday_ops.watchdog_latch import WatchdogLatch

class Delivering:
    delivers = True
    def __init__(self, path):
        self.path = Path(path)
    def send(self, text):
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\\n")

result = WatchdogLatch(sys.argv[1], Delivering(sys.argv[2])).observe(False, "same condition")
print(json.dumps({"changed": result.changed, "delivered": result.delivered}))
"""
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}

    def tick() -> dict[str, object]:
        completed = subprocess.run(
            [sys.executable, "-c", script, str(latch), str(delivered)],
            cwd=Path(__file__).parents[1],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(completed.stdout.strip().splitlines()[-1])

    first = tick()
    second = tick()

    assert first == {"changed": True, "delivered": True}
    assert second == {"changed": False, "delivered": False}
    assert len(delivered.read_text(encoding="utf-8").splitlines()) == 1
    assert json.loads(latch.read_text(encoding="utf-8"))["failing"] is True
    if os.name != "nt":
        assert latch.stat().st_mode & 0o777 == 0o600


def test_a_transient_probe_miss_does_not_alert_or_clear_a_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "watchdog-latch.json"
    notifier = Delivering()
    latch = WatchdogLatch(path, notifier)
    assert latch.observe(False, "site down", condition="site=restart_failed").changed

    transient = latch.observe_transient("site probe_flaky: first miss")
    assert transient.changed is False
    assert transient.healthy is False
    assert len(notifier.messages) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["failing"] is True

    recovered = latch.observe(True, "site healthy")
    assert recovered.changed is True
    assert len(notifier.messages) == 2
    assert "recovered" in notifier.messages[-1]


def test_a_new_failure_class_alerts_while_already_failing(tmp_path: Path) -> None:
    path = tmp_path / "watchdog-latch.json"
    notifier = Delivering()
    latch = WatchdogLatch(path, notifier)
    assert latch.observe(False, "site down", condition="site=restart_failed").changed

    changed = latch.observe(False, "tunnel down", condition="site=healthy;tunnel=down")
    assert changed.changed is True
    assert len(notifier.messages) == 2
    again = latch.observe(False, "tunnel down", condition="site=healthy;tunnel=down")
    assert again.changed is False
    assert len(notifier.messages) == 2


def test_announce_does_not_change_the_latch_state(tmp_path: Path) -> None:
    path = tmp_path / "watchdog-latch.json"
    notifier = Delivering()
    latch = WatchdogLatch(path, notifier)
    assert latch.observe(True, "healthy").changed is False
    notice = latch.announce("site restarted")
    assert notice.delivered is True
    assert len(notifier.messages) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["failing"] is False
