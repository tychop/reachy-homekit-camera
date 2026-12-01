"""Guarding is on when the HomeKit switch is on or the schedule is open."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, tzinfo
from zoneinfo import ZoneInfo

DAY_INDEX = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
    "ma": 0,
    "di": 1,
    "wo": 2,
    "do": 3,
    "vr": 4,
    "za": 5,
    "zo": 6,
}


class ScheduleError(ValueError):
    """The schedule in the configuration is invalid."""


def parse_clock(value: str) -> int:
    """Turn 'HH:MM' into minutes since midnight. '24:00' is the end of the day."""

    text = str(value).strip()
    if text in {"24:00", "24:00:00"}:
        return 24 * 60
    parts = text.split(":")
    if len(parts) < 2:
        raise ScheduleError(f"Tijd '{value}' moet HH:MM zijn.")
    hour, minute = int(parts[0]), int(parts[1])
    if hour == 24 and minute == 0:
        return 24 * 60
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScheduleError(f"Tijd '{value}' valt buiten 00:00–24:00.")
    return hour * 60 + minute


def format_clock(minutes: int) -> str:
    if minutes >= 24 * 60:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class Window:
    """One window. `days` are the weekdays on which the window starts (Monday = 0).

    When `end_minute` is less than or equal to `start_minute`, the window
    over middernacht tot de volgende dag.
    """

    days: frozenset[int]
    start_minute: int
    end_minute: int

    def contains(self, local: datetime) -> bool:
        minute = local.hour * 60 + local.minute
        weekday = local.weekday()
        if self.end_minute > self.start_minute:
            return weekday in self.days and self.start_minute <= minute < self.end_minute
        if minute >= self.start_minute and weekday in self.days:
            return True
        previous = (weekday - 1) % 7
        return minute < self.end_minute and previous in self.days


@dataclass(frozen=True)
class Schedule:
    timezone: str
    windows: tuple[Window, ...]

    def zone(self) -> tzinfo:
        return ZoneInfo(self.timezone)

    def allows(self, now: datetime) -> bool:
        """No windows: the schedule does not guard. Only the Guard switch counts."""

        if not self.windows:
            return False
        local = now.astimezone(self.zone()) if now.tzinfo else now.replace(tzinfo=self.zone())
        return any(window.contains(local) for window in self.windows)


def is_guarding(switch_on: bool, schedule: Schedule, now: datetime) -> bool:
    """Guarding is the switch (nobody home) or an open schedule window."""

    return bool(switch_on) or schedule.allows(now)


def guard_reason(switch_on: bool, schedule_open: bool) -> str | None:
    """Why guarding is on. The switch wins when both are true."""

    if switch_on:
        return "guard_switch"
    if schedule_open:
        return "schema"
    return None


def parse_days(raw: list) -> frozenset[int]:
    if not raw:
        raise ScheduleError("A window needs at least one day.")
    days: set[int] = set()
    for item in raw:
        key = str(item).strip().lower()
        if key not in DAY_INDEX:
            raise ScheduleError(f"Onbekende dag '{item}'. Gebruik mon…sun of ma…zo.")
        days.add(DAY_INDEX[key])
    return frozenset(days)


def window_from_dict(raw: dict) -> Window:
    try:
        days = parse_days(list(raw["days"]))
        start = parse_clock(str(raw["start"]))
        end = parse_clock(str(raw["end"]))
    except KeyError as exc:
        raise ScheduleError(f"Venster mist veld {exc}.") from exc
    if start == end:
        raise ScheduleError("Start en einde zijn gelijk; dat venster is leeg.")
    return Window(days=days, start_minute=start, end_minute=end)


def schedule_from_dict(raw: dict | None, timezone: str) -> Schedule:
    raw = raw or {}
    tz_name = str(raw.get("timezone") or timezone)
    try:
        ZoneInfo(tz_name)
    except Exception as exc:  # noqa: BLE001 - zoneinfo raises several types
        raise ScheduleError(f"Onbekende tijdzone '{tz_name}'.") from exc
    windows = tuple(window_from_dict(item) for item in raw.get("windows") or [])
    return Schedule(timezone=tz_name, windows=windows)
