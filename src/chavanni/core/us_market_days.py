"""Which days US stock exchanges traded, to tell a holiday from a missing price.

NYSE's holiday rules, checked against the calendar it publishes for 2026 to 2028. A one-off closure
has to be added by hand; until then that day only looks like a missing price.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

_SATURDAY = 5
# National days of mourning since the bundled exchange rates start in 2020.
_ONE_OFF_CLOSURES = frozenset({date(2025, 1, 9)})
_FIRST_JUNETEENTH = 2022


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous algorithm)."""
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def _nth_monday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(-first.weekday()) % 7 + 7 * (n - 1))


def _observed(day: date) -> date:
    if day.weekday() == _SATURDAY:
        return day - timedelta(days=1)
    return day + timedelta(days=1) if day.weekday() == 6 else day


@lru_cache(maxsize=32)
def _holidays(year: int) -> frozenset[date]:
    last_of_may = date(year, 5, 31)
    first_of_november = date(year, 11, 1)
    days = {
        _nth_monday(year, 1, 3),
        _nth_monday(year, 2, 3),
        _easter(year) - timedelta(days=2),
        last_of_may - timedelta(days=last_of_may.weekday()),
        _observed(date(year, 7, 4)),
        _nth_monday(year, 9, 1),
        first_of_november + timedelta(days=(3 - first_of_november.weekday()) % 7 + 21),
        _observed(date(year, 12, 25)),
    }
    if year >= _FIRST_JUNETEENTH:
        days.add(_observed(date(year, 6, 19)))
    new_year = date(year, 1, 1)
    # A Saturday 1 January doesn't close the last trading day of the year before.
    if new_year.weekday() != _SATURDAY:
        days.add(_observed(new_year))
    return frozenset(days)


def is_us_trading_day(day: date) -> bool:
    return (
        day.weekday() < _SATURDAY
        and day not in _holidays(day.year)
        and day not in _ONE_OFF_CLOSURES
    )


def last_us_trading_day(day: date) -> date:
    """The day itself when the exchanges traded, else the last day before it that they did."""
    while not is_us_trading_day(day):
        day -= timedelta(days=1)
    return day
