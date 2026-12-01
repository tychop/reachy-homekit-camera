from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from reachy_homekit_camera.guard import Schedule, Window, guard_reason, is_guarding, parse_clock, window_from_dict

AMSTERDAM = ZoneInfo("Europe/Amsterdam")


def at(year, month, day, hour, minute) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=AMSTERDAM)


def all_day() -> Schedule:
    return Schedule("Europe/Amsterdam", (Window(frozenset(range(7)), 0, 24 * 60),))


def test_guarding_is_switch_or_schedule():
    schedule = all_day()
    now = at(2026, 6, 3, 15, 0)
    assert is_guarding(True, schedule, now)
    assert is_guarding(False, schedule, now)
    assert guard_reason(True, True) == "guard_switch"
    assert guard_reason(False, True) == "schema"
    assert guard_reason(False, False) is None


def test_switch_on_guards_even_outside_the_schedule():
    window = Window(frozenset(range(5)), parse_clock("09:00"), parse_clock("17:00"))
    schedule = Schedule("Europe/Amsterdam", (window,))
    wednesday = at(2026, 6, 3, 18, 0)
    assert is_guarding(True, schedule, wednesday)
    assert not schedule.allows(wednesday)
    assert is_guarding(True, schedule, at(2026, 6, 3, 9, 0))
    sunday = at(2026, 6, 7, 12, 0)
    assert is_guarding(True, schedule, sunday)
    assert not is_guarding(False, schedule, sunday)


def test_overnight_window_uses_the_start_day():
    window = window_from_dict({"days": ["fri"], "start": "22:00", "end": "06:00"})
    schedule = Schedule("Europe/Amsterdam", (window,))
    assert schedule.allows(at(2026, 6, 5, 23, 15))
    assert schedule.allows(at(2026, 6, 6, 5, 30))
    assert not schedule.allows(at(2026, 6, 6, 12, 0))
    assert not schedule.allows(at(2026, 6, 4, 23, 0))


def test_empty_schedule_leaves_guarding_to_the_switch():
    schedule = Schedule("Europe/Amsterdam", ())
    moment = at(2026, 1, 1, 3, 0)
    assert not schedule.allows(moment)
    assert is_guarding(True, schedule, moment)
    assert not is_guarding(False, schedule, moment)
    assert guard_reason(True, False) == "guard_switch"


def test_dutch_day_names_and_end_of_day():
    window = window_from_dict({"days": ["ma", "zo"], "start": "00:00", "end": "24:00"})
    assert 0 in window.days and 6 in window.days
    assert window.end_minute == 24 * 60


def test_bad_clock():
    with pytest.raises(Exception):
        parse_clock("25:00")
