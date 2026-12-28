"""Time helpers. All business dates are IST dates, never UTC dates."""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import config


def tz() -> ZoneInfo:
    return ZoneInfo(config.get().app_tz)


def now() -> datetime:
    return datetime.now(tz())


def now_iso() -> str:
    return now().isoformat(timespec="milliseconds")


def today() -> date:
    return now().date()


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


def parse_date(value: str) -> date:
    return date.fromisoformat(value)


def last_day_of_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def clamp_day(year: int, month: int, day: int) -> date:
    """The `day`th of that month, or the last day when the month is shorter.

    This is the SIP month-end rule: a SIP anchored on the 31st runs on 28 Feb
    (29 in a leap year), 30 Apr, and so on.
    """
    return date(year, month, min(day, last_day_of_month(year, month)))


def add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    return clamp_day(y, m, d.day)


def add_days(d: date, days: int) -> date:
    return d + timedelta(days=days)


def weekday_mon0(d: date) -> int:
    return d.weekday()
