"""GPU minutes are utilisation, not wall clock, and unknown is not zero."""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from faraday_ops import budget, config

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


def cfg():
    return config.load()


def test_utilisation_counts_and_idle_does_not():
    day = "2026-11-22"
    state = budget.empty_state(day)
    busy = budget.tick(state, budget.GpuSample(util_pct=80, temp_c=60, measured=True), day=day, seconds=15)
    assert round(busy["minutes"], 4) == 0.25
    idle = budget.tick(busy, budget.GpuSample(util_pct=3, temp_c=40, measured=True), day=day, seconds=15)
    assert idle["minutes"] == busy["minutes"]
    assert idle["samples"] == 2
    assert idle["counted"] == 1


def test_an_unmeasured_card_never_counts():
    state = budget.tick(
        budget.empty_state("2026-11-22"),
        budget.GpuSample(measured=False, detail="nvidia-smi missing"),
        day="2026-11-22",
        seconds=15,
    )
    assert state["minutes"] == 0.0
    assert state["measured"] is False


def test_a_new_day_resets_the_counter():
    state = budget.tick(
        budget.empty_state("2026-11-21"),
        budget.GpuSample(util_pct=95, measured=True),
        day="2026-11-21",
        seconds=60,
    )
    assert state["minutes"] == 1.0
    rolled = budget.tick(state, budget.GpuSample(util_pct=95, measured=True), day="2026-11-22")
    assert rolled["minutes"] == 0.25
    assert rolled["day"] == "2026-11-22"


def test_parse_sample_reads_the_csv_row():
    sample = budget.parse_sample("87, 61, 12000\n")
    assert sample.measured is True
    assert sample.util_pct == 87
    assert sample.temp_c == 61


def test_parse_sample_treats_nonsense_as_unmeasured():
    assert budget.parse_sample("").measured is False
    assert budget.parse_sample("garbage").measured is False
    assert budget.parse_sample("[N/A], [N/A], [N/A]").measured is False


def test_compute_usage_keeps_pid_and_vram_for_the_presence_floor(monkeypatch):
    monkeypatch.setattr(budget.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(
        budget.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="4242, 56\n5151, [N/A]\n",
            stderr="",
        ),
    )

    usage, why = budget.compute_usage()

    assert why == ""
    assert usage == {4242: 56, 5151: None}
    assert budget.compute_pids() == ({4242, 5151}, "")


def test_gpu_work_is_refused_when_the_card_is_unmeasured():
    allowed, why = budget.may_spend_gpu(
        cfg(), budget.GpuSample(measured=False, detail="nvidia-smi not installed")
    )
    assert allowed is False
    assert "unmeasured" in why


def test_gpu_work_is_refused_on_a_hot_card():
    allowed, why = budget.may_spend_gpu(
        cfg(),
        budget.GpuSample(util_pct=10, temp_c=90, measured=True),
        state=budget.empty_state("2026-11-22"),
        day="2026-11-22",
    )
    assert allowed is False
    assert "90C" in why


def test_gpu_work_is_refused_when_the_day_is_spent():
    state = budget.empty_state("2026-11-22")
    state["minutes"] = budget.daily_cap(cfg())
    allowed, why = budget.may_spend_gpu(
        cfg(), budget.GpuSample(util_pct=5, temp_c=50, measured=True), state=state, day="2026-11-22"
    )
    assert allowed is False
    assert "GPU minutes" in why


def test_a_cool_card_with_budget_may_start():
    allowed, why = budget.may_spend_gpu(
        cfg(),
        budget.GpuSample(util_pct=5, temp_c=50, measured=True),
        state=budget.empty_state("2026-11-22"),
        day="2026-11-22",
    )
    assert allowed is True, why


def test_job_costs_round_trip_and_corruption_is_unknown(tmp_path):
    path = tmp_path / "job_costs.json"
    budget.record_job_cost(cfg(), "order:7", 2.5, path=path)
    assert budget.job_costs(cfg(), path=path) == {"order:7": 2.5}
    path.write_text("{not json", encoding="utf-8")
    assert budget.job_costs(cfg(), path=path) == {}


def test_record_sample_persists_the_day(tmp_path):
    result = budget.record_sample(
        cfg(),
        path=tmp_path / "budget.json",
        sample=budget.GpuSample(util_pct=90, temp_c=55, measured=True),
        now=MOMENT,
        seconds=60,
    )
    assert (tmp_path / "budget.json").is_file()
    assert result["minutes"] == 1.0
    assert budget.load_state(cfg(), path=tmp_path / "budget.json")["day"] == result["day"]


def test_a_local_day_is_the_owners_day_not_utc():
    # The logical day follows `system.timezone` in the config, so the test sets it
    # itself instead of relying on the shipped file (the public config drops it).
    owner = cfg()
    owner.setdefault("system", {})["timezone"] = "Etc/GMT+7"
    # 07:00 UTC is already the 22nd at UTC-7; 02:00 UTC is still the 21st.
    assert budget.local_day(owner, datetime(2026, 11, 22, 7, 0, tzinfo=UTC)) == "2026-11-22"
    assert budget.local_day(owner, datetime(2026, 11, 22, 2, 0, tzinfo=UTC)) == "2026-11-21"


COOL = budget.GpuSample(util_pct=90, temp_c=50, measured=True)


def test_an_unreadable_budget_is_a_spent_day_not_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    budget.state_path(cfg()).write_text('{"day": "2026-11-22", "minu', encoding="utf-8")

    allowed, why = budget.may_spend_gpu(cfg(), COOL)

    assert allowed is False
    assert "GPU minutes" in why


def test_a_sample_after_an_unreadable_budget_keeps_the_day_closed(tmp_path):
    path = tmp_path / "budget.json"
    path.write_text("{truncated", encoding="utf-8")

    result = budget.record_sample(cfg(), path=path, sample=COOL, now=MOMENT, seconds=15)

    assert result["minutes"] >= result["cap"]
    state = budget.load_state(cfg(), path=path)
    assert budget.spent_minutes(state, result["day"]) >= budget.daily_cap(cfg())


def test_a_missing_budget_is_still_a_fresh_day(tmp_path):
    state = budget.load_state(cfg(), path=tmp_path / "absent.json")
    assert state["minutes"] == 0.0


def test_concurrent_samples_lose_no_credit(tmp_path):
    import threading

    path = tmp_path / "budget.json"
    errors: list[BaseException] = []

    def writer():
        for _ in range(25):
            try:
                budget.record_sample(cfg(), path=path, sample=COOL, now=MOMENT, seconds=15)
            except BaseException as exc:  # noqa: BLE001 - collected for the assert
                errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    state = budget.load_state(cfg(), path=path)
    assert state["samples"] == 200
    assert state["minutes"] == 200 * 15 / 60


def test_the_budget_write_does_not_use_a_shared_temp_name(tmp_path):
    path = tmp_path / "budget.json"
    (tmp_path / "budget.json.tmp").mkdir()

    budget.record_sample(cfg(), path=path, sample=COOL, now=MOMENT, seconds=60)

    assert budget.load_state(cfg(), path=path)["minutes"] == 1.0
