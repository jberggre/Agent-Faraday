"""Extending today's GPU budget, and resetting it: the owner's two controls over the daily cap."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops import budget

CFG = {"daemon": {"gpu_minutes_per_day": 100}}
NOON = datetime(2026, 11, 27, 19, 0, tzinfo=UTC)  # a time in the middle of the local day


def _state(tmp_path: Path) -> Path:
    return tmp_path / "daemon_budget.json"


def _spent(tmp_path: Path, minutes: float, *, when: datetime = NOON, **extra) -> None:
    day = budget.local_day(CFG, when)
    state = {**budget.empty_state(day), "minutes": minutes, **extra}
    budget.save_state(CFG, state, path=_state(tmp_path))


def test_the_cap_is_the_configured_one_until_it_is_extended(tmp_path: Path) -> None:
    assert budget.daily_cap(CFG, path=_state(tmp_path)) == 100.0


def test_extending_raises_todays_cap_and_accumulates(tmp_path: Path) -> None:
    _spent(tmp_path, 100.0)
    first = budget.extend(CFG, 60, path=_state(tmp_path), now=NOON)
    second = budget.extend(CFG, 30, path=_state(tmp_path), now=NOON)
    assert first["cap"] == 160.0 and second["cap"] == 190.0
    assert second["spent"] == 100.0 and second["remaining"] == 90.0
    assert budget.load_state(CFG, path=_state(tmp_path))["extra_minutes"] == 90.0


def test_an_extension_ends_with_the_day(tmp_path: Path) -> None:
    yesterday = NOON - timedelta(days=1)
    _spent(tmp_path, 50.0, when=yesterday, extra_minutes=200.0)
    state = budget.load_state(CFG, path=_state(tmp_path))
    assert budget.extra_minutes(state, budget.local_day(CFG, NOON)) == 0.0
    assert budget.extend(CFG, 60, path=_state(tmp_path), now=NOON)["cap"] == 160.0  # a new day starts from the base


@pytest.mark.parametrize("bad", [0, -5, float("nan"), float("inf"), 24 * 60 + 1])
def test_a_nonsense_extension_is_refused(tmp_path: Path, bad: float) -> None:
    _spent(tmp_path, 10.0)
    with pytest.raises(ValueError):
        budget.extend(CFG, bad, path=_state(tmp_path), now=NOON)
    assert budget.load_state(CFG, path=_state(tmp_path)).get("extra_minutes", 0) == 0


def test_an_unreadable_state_cannot_be_extended(tmp_path: Path) -> None:
    _state(tmp_path).write_text("{not json", encoding="utf-8")
    with pytest.raises(budget.BudgetError, match="reset"):
        budget.extend(CFG, 60, path=_state(tmp_path), now=NOON)


def test_the_start_gate_and_the_sampler_use_the_extended_cap(tmp_path: Path) -> None:
    _spent(tmp_path, 100.0)
    cool = budget.GpuSample(util_pct=10, temp_c=40, measured=True)
    state = budget.load_state(CFG, path=_state(tmp_path))
    day = budget.local_day(CFG, NOON)
    assert budget.may_spend_gpu(CFG, cool, state=state, day=day, cap=budget.daily_cap(CFG, path=_state(tmp_path)))[0] is False
    budget.extend(CFG, 60, path=_state(tmp_path), now=NOON)
    result = budget.record_sample(CFG, path=_state(tmp_path), now=NOON + timedelta(seconds=15), sample=cool, seconds=15)
    assert result["cap"] == 160.0 and result["remaining"] == 60.0


def test_reset_zeroes_today_and_keeps_a_backup(tmp_path: Path) -> None:
    _spent(tmp_path, 365.0, extra_minutes=60.0)
    summary = budget.reset_today(CFG, path=_state(tmp_path), now=NOON)
    state = json.loads(_state(tmp_path).read_text(encoding="utf-8"))
    assert state["minutes"] == 0.0 and state.get("extra_minutes", 0) == 0 and state["resets"] == 1
    backup = Path(summary["backup"])
    assert backup.is_file() and json.loads(backup.read_text(encoding="utf-8"))["minutes"] == 365.0
    assert summary["cap"] == 100.0 and summary["remaining"] == 100.0


def test_reset_repairs_an_unreadable_state_and_works_when_there_is_none(tmp_path: Path) -> None:
    _state(tmp_path).write_text("{not json", encoding="utf-8")
    assert budget.reset_today(CFG, path=_state(tmp_path), now=NOON)["remaining"] == 100.0
    other = tmp_path / "fresh" / "daemon_budget.json"
    summary = budget.reset_today(CFG, path=other, now=NOON)
    assert summary["backup"] is None and summary["remaining"] == 100.0


def test_only_the_newest_backups_are_kept(tmp_path: Path) -> None:
    for i in range(8):
        _spent(tmp_path, float(i + 1))
        budget.reset_today(CFG, path=_state(tmp_path), now=NOON + timedelta(minutes=i))
    assert len(list(tmp_path.glob("daemon_budget.json.bak-*"))) == budget.KEEP_BACKUPS


@pytest.mark.parametrize("raw,expected", [(None, 60.0), (0, 60.0), (-5, 60.0), ("abc", 60.0), (float("nan"), 60.0), (15, 15.0), ("30", 30.0)])
def test_the_extend_step_setting_falls_back_to_an_hour_when_it_is_nonsense(raw, expected) -> None:
    assert budget.extend_step({"daemon": {"gpu_extend_step_minutes": raw}}) == expected
    assert budget.extend_step({}) == 60.0
