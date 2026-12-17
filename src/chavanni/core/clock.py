"""One clock for business dates.

Timestamps are stored in UTC (`datetime.now(UTC).isoformat()`), but every business date — "today",
the current financial year, statement age, backup file names, feed target dates — is an Indian
(IST, UTC+05:30) calendar date. Never use `date.today()` or `substr(<utc timestamp>, 1, 10)` for a
business date: both follow the server's local zone or UTC, and between 00:00 and 05:30 IST they give
yesterday.

Tests pin the clock by monkeypatching `chavanni.core.clock.now_utc`; every helper here reads it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def now_utc() -> datetime:
    """Current instant as an aware UTC datetime (the single patch point for tests)."""
    return datetime.now(UTC)


def now_ist() -> datetime:
    """Current instant as an aware IST datetime."""
    return now_utc().astimezone(IST)


def today_ist() -> date:
    """Today's business date in India."""
    return now_ist().date()


def to_ist_date(ts: str | datetime) -> date:
    """IST calendar date of a stored timestamp (ISO string or datetime).

    Naive values are treated as UTC, because that is how Chavanni stores them.
    """
    dt = datetime.fromisoformat(ts) if isinstance(ts, str) else ts
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(IST).date()


def current_fy_label() -> str:
    """Indian financial year (e.g. '2026-27') containing today's IST business date."""
    d = today_ist()
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"
