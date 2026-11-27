import time

from faraday_ops.workbench import EventBus, WorkbenchStore


def make_bus(tmp_path, **kwargs):
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    store.create_run("run-1")
    return store, EventBus(store, **kwargs)


def test_sequence_is_monotonic_and_survives_restart(tmp_path):
    store, bus = make_bus(tmp_path)
    assert [bus.publish("run-1", "text", {"n": n})["seq"] for n in range(3)] == [
        1,
        2,
        3,
    ]
    restarted = EventBus(WorkbenchStore(store.path))
    assert [event["seq"] for event in restarted.since("run-1", 1)] == [2, 3]


def test_retention_is_bounded(tmp_path):
    _store, bus = make_bus(tmp_path, max_events_per_run=2)
    for n in range(3):
        bus.publish("run-1", "text", {"n": n})
    assert [event["seq"] for event in bus.since("run-1")] == [2, 3]


def test_slow_subscriber_does_not_block_writer(tmp_path):
    _store, bus = make_bus(tmp_path, queue_size=2)
    bus.publish("run-1", "text", {"n": 0})
    subscription = bus.subscribe("run-1")
    assert next(subscription)["seq"] == 1
    started = time.monotonic()
    for n in range(1, 20):
        bus.publish("run-1", "text", {"n": n})
    assert time.monotonic() - started < 1.0
    assert bus.dropped > 0
    subscription.close()


def test_subscription_replays_then_follows_live_events(tmp_path):
    _store, bus = make_bus(tmp_path)
    bus.publish("run-1", "text", {"n": 1})
    subscription = bus.subscribe("run-1", after=0)
    assert next(subscription)["seq"] == 1
    bus.publish("run-1", "text", {"n": 2})
    assert next(subscription)["seq"] == 2
    subscription.close()


def test_subscription_never_receives_another_runs_events(tmp_path):
    store, bus = make_bus(tmp_path)
    store.create_run("run-2")
    subscription = bus.subscribe("run-1")
    bus.publish("run-2", "text", {"n": "other"})
    bus.publish("run-1", "text", {"n": "mine"})
    event = next(subscription)
    assert event["run_id"] == "run-1"
    assert event["data"] == {"n": "mine"}
    subscription.close()
