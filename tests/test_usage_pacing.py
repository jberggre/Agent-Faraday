"""The pacing rule behind "use all paid usage": push, keep, or hold one paid helper."""
from datetime import UTC, datetime, timedelta

from faraday_ops.usage_monitor import pacing

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def session(used, minutes_to_reset):
    return pacing.Window("Session · 5h", used, NOW + timedelta(minutes=minutes_to_reset))


def week(used, hours_to_reset):
    return pacing.Window("Week", used, NOW + timedelta(hours=hours_to_reset))


def test_a_5_hour_window_about_to_reset_with_room_left_is_pushed():
    decision = pacing.decide([session(40, 45), week(50, 84)], now=NOW)
    assert decision.verdict == "push"
    assert "5-hour" in decision.reason


def test_a_5_hour_window_far_from_its_reset_is_not_pushed_on_its_own():
    assert pacing.decide([session(40, 240), week(50, 84)], now=NOW).verdict == "keep"


def test_ahead_of_the_weekly_pace_holds_even_near_a_5_hour_reset():
    # Half the week is left but 80% is gone: spending more now would run out before the weekly reset.
    decision = pacing.decide([session(10, 30), week(80, 84)], now=NOW)
    assert decision.verdict == "hold"
    assert "week" in decision.reason


def test_behind_the_weekly_pace_is_pushed():
    # One day left of seven and only 40% used: the rest would be lost at the reset.
    assert pacing.decide([session(20, 240), week(40, 24)], now=NOW).verdict == "push"


def test_on_the_weekly_pace_is_kept():
    assert pacing.decide([session(20, 240), week(50, 84)], now=NOW).verdict == "keep"


def test_a_used_up_window_is_never_pushed():
    assert pacing.decide([session(100, 30), week(30, 24)], now=NOW).verdict == "spent"
    assert pacing.decide([session(10, 30), week(100, 24)], now=NOW).verdict == "spent"


def test_a_used_up_window_that_already_reset_does_not_count():
    assert pacing.decide([session(100, -5), week(50, 84)], now=NOW).verdict == "keep"


def test_the_tightest_window_of_each_kind_decides():
    windows = [session(40, 45), week(50, 84), pacing.Window("Week · Opus", 85, NOW + timedelta(hours=84))]
    assert pacing.decide(windows, now=NOW).verdict == "hold"


def test_a_5_hour_window_alone_still_pushes_before_its_reset():
    assert pacing.decide([session(30, 50)], now=NOW).verdict == "push"


def test_nothing_known_keeps_the_helper_where_it_was():
    assert pacing.decide([], now=NOW).verdict == "keep"
    assert pacing.decide([pacing.Window("Premium requests", 20, None)], now=NOW).verdict == "keep"


def test_a_5_hour_window_nearly_used_is_not_pushed():
    assert pacing.decide([session(95, 30), week(50, 84)], now=NOW).verdict == "keep"


def test_the_week_pace_target_is_reported():
    decision = pacing.decide([session(20, 240), week(50, 84)], now=NOW)
    assert round(decision.week_target) == 50


def test_window_kinds_follow_the_labels_codemode_uses():
    assert pacing.kind("Session · 5h") == "session"
    assert pacing.kind("Gemini · 5h") == "session"
    assert pacing.kind("5-hour") == "session"
    assert pacing.kind("Week") == "week"
    assert pacing.kind("Claude/GPT · week") == "week"
    assert pacing.kind("7-day") == "week"
    assert pacing.kind("Premium requests") == ""
