"""Look for a split that explains a sale with no purchase, after an import.

A split can give a share a new ISIN. When the trades before and after it are imported but the split
isn't recorded, the shares sold look like another company's. NSE's daily price files show which day
the ISIN changed, and reading the announcements around that day puts the split in the Inbox. Nothing
is applied here.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import threading
from dataclasses import dataclass
from datetime import date, timedelta

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.feeds.corporate_actions_nse import (
    NO_DATA_DAYS_KEY,
    ShareIsins,
    load_feed_date_set,
    read_share_isins,
    save_feed_date_set,
)
from chavanni.core.feeds.corporate_actions_sync import (
    BUILTIN_CA_PROPOSER_ENABLED_KEY,
    corporate_actions_sync_enabled,
)
from chavanni.core.feeds.nse_bhavcopy import BROWSER_HEADERS
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.listing import _normalize_ticker
from chavanni.core.ledger.models import ZERO
from chavanni.core.settings import get_app_settings
from chavanni.core.tax.fund_class import is_indian_isin

log = logging.getLogger(__name__)

# app_settings row with the lookups that found nothing, so the next import doesn't ask again.
NOTHING_FOUND_KEY = "feed_state_isin_change_nothing_found"
# For one run, over all shares. A share needs about 20: 12 to find the day, then the files around it.
MAX_REQUESTS = 100
# How far apart two sessions can be when only weekends and holidays are between them. It is also how
# long NSE can take to publish a file.
_MAX_GAP_DAYS = 7
# Enough to read the announcements of the longest gap.
_ANNOUNCEMENT_REQUESTS = 25


@dataclass(frozen=True, slots=True)
class MissedChange:
    """A share sold under `new_isin`, with its purchases still under `old_isin`."""

    symbol: str
    old_isin: str
    new_isin: str
    last_old_trade: date
    first_new_trade: date

    @property
    def key(self) -> str:
        return f"{self.old_isin}:{self.new_isin}:{self.last_old_trade}:{self.first_new_trade}"


class _Stopped(httpx.RequestError):
    """No more requests this run. As a request error, a backfill reports it for the days left."""


class _Unreadable(Exception):
    """A price file couldn't be read now, but a later run may get it."""


def possible_missed_changes(conn: sqlite3.Connection) -> list[MissedChange]:
    """Unmatched Indian share sales whose account holds the same ticker under one other ISIN."""
    ledger = load_ledger(conn)
    replay = replay_lots(ledger)
    trades: dict[int, list[date]] = {}
    for ev in ledger.events:
        if ev.event_type in ("BUY", "SELL"):
            trades.setdefault(ev.instrument_id, []).append(ev.trade_date)

    def share(instrument_id: int) -> tuple[str, str] | None:
        inst = ledger.instruments.get(instrument_id)
        if (
            inst is None
            or inst.currency != "INR"
            or inst.effective_kind not in ("equity", "etf")
            or not is_indian_isin(inst.isin)
        ):
            return None
        symbol = _normalize_ticker(inst.ticker)
        return (symbol, str(inst.isin)) if symbol else None

    found: set[MissedChange] = set()
    for short in replay.unmatched_disposals:
        new = share(short.instrument_id)
        if new is None or short.unmatched_reason or short.instrument_id not in trades:
            continue
        old = {
            lot.instrument_id: other
            for lot in replay.open_lots
            if lot.account_id == short.account_id
            and lot.instrument_id != short.instrument_id
            and lot.instrument_id in trades
            and lot.remaining_units > ZERO
            and (other := share(lot.instrument_id)) is not None
            and other[0] == new[0]
            # The first 7 characters name the company, and another one can use the ticker later.
            and other[1][:7] == new[1][:7]
        }
        if len(old) != 1:
            continue
        [(old_id, (_symbol, old_isin))] = old.items()
        change = MissedChange(
            new[0], old_isin, new[1], max(trades[old_id]), min(trades[short.instrument_id])
        )
        if change.last_old_trade < change.first_new_trade:
            found.add(change)
    return sorted(found, key=lambda c: c.key)


class _Sessions:
    """Which ISINs each wanted share had on a day. Shares looked up in one run share the files."""

    def __init__(self, client: httpx.Client, symbols: set[str]) -> None:
        self._client = client
        self._symbols = symbols
        self._read: dict[date, ShareIsins] = {}

    def isin(self, symbol: str, day: date) -> str | None:
        """None when the day can't tell: no session, share not traded, or two ISINs at once."""
        if day.weekday() >= 5 or day > today_ist():
            return None
        if day not in self._read:
            isins, error = read_share_isins(self._client, day, self._symbols)
            if error is not None and error != "HTTP 404":
                raise _Unreadable(f"{day}: {error}")
            self._read[day] = isins
        isins_that_day = self._read[day].get(symbol, frozenset())
        return next(iter(isins_that_day)) if len(isins_that_day) == 1 else None


def _find_change(sessions: _Sessions, change: MissedChange) -> tuple[date, date] | None:
    """The last day with the old ISIN and the first with the new one, or None if that isn't clear."""

    def first_known(days: list[date]) -> tuple[date, str] | None:
        for day in days:
            if (isin := sessions.isin(change.symbol, day)) is not None:
                return day, isin
        return None

    steps = [timedelta(days=n) for n in range(_MAX_GAP_DAYS + 1)]
    start = first_known([change.last_old_trade - step for step in steps])
    if start is None or start[1] != change.old_isin:
        return None
    end = first_known([change.first_new_trade + step for step in steps])
    if end is None or end[1] != change.new_isin:
        return None
    last_old, first_new = start[0], end[0]
    while True:
        between = [
            last_old + timedelta(days=n) for n in range(1, (first_new - last_old).days)
        ]
        middle = last_old + (first_new - last_old) / 2
        nearest = sorted(between, key=lambda day: abs(day - middle))
        # Without this limit, a long suspension would use up the requests of every run.
        known = first_known(nearest[: 2 * _MAX_GAP_DAYS + 1])
        if known is None:
            break
        day, isin = known
        if isin == change.old_isin:
            last_old = day
        elif isin == change.new_isin:
            first_new = day
        else:
            return None  # It changed more than once.
    # A longer gap is a suspension, and the day it changed can't be known.
    return (last_old, first_new) if (first_new - last_old).days <= _MAX_GAP_DAYS else None


def _announcement_saved(conn: sqlite3.Connection, change: MissedChange) -> bool:
    # The old ISIN can still trade on the ex-date and after it, until the record date.
    earliest = change.last_old_trade - timedelta(days=_MAX_GAP_DAYS)
    return (
        conn.execute(
            "SELECT 1 FROM corporate_action_feed WHERE isin = ? AND new_isin = ? "
            "AND ex_date BETWEEN ? AND ?",
            (
                change.old_isin,
                change.new_isin,
                earliest.isoformat(),
                change.first_new_trade.isoformat(),
            ),
        ).fetchone()
        is not None
    )


def _listed_after_split(conn: sqlite3.Connection, change: MissedChange, day: date) -> bool:
    """Whether the file of `day` had this share's action, on or after its ex-date."""
    return (
        conn.execute(
            "SELECT 1 FROM corporate_action_feed WHERE source = 'nse_pr_bc' AND symbol = ? "
            "AND trade_date = ? AND ex_date <= trade_date "
            "AND event_category IN ('split', 'split_and_bonus')",
            (change.symbol, day.isoformat()),
        ).fetchone()
        is not None
    )


def _allowed(config: Config, conn: sqlite3.Connection) -> bool:
    from chavanni.core.data_mode import read_active_mode

    return (
        not config.sample_mode
        and read_active_mode(config) != "sample"
        and corporate_actions_sync_enabled(conn)
        and get_app_settings(conn).get(BUILTIN_CA_PROPOSER_ENABLED_KEY, "true") == "true"
    )


def find_missed_isin_changes(
    config: Config,
    *,
    stop: threading.Event,
    transport: httpx.BaseTransport | None = None,
    lock_retry_seconds: float = 1.0,
    max_lock_retries: int = 10,
) -> None:
    """Find the day of each possible ISIN change and read NSE's announcements around it.

    That queues the split and ISIN change in the Inbox when NSE announced one. It must not run while
    this process holds the corporate-action sync's lock.
    """
    from chavanni.core.jobs import JobAlreadyRunning, run_corporate_actions_backfill_job

    requests_left = MAX_REQUESTS

    def count(_request: httpx.Request) -> None:
        nonlocal requests_left
        if stop.is_set() or not _allowed(config, conn):
            raise _Stopped("stopped or turned off")
        if requests_left <= 0:
            raise _Stopped("request limit reached")
        requests_left -= 1

    conn = connect_rw(config.db_path)
    try:
        if not _allowed(config, conn):
            return
        nothing_found = load_feed_date_set(conn, NOTHING_FOUND_KEY)
        changes = [
            change
            for change in possible_missed_changes(conn)
            if change.key not in nothing_found and not _announcement_saved(conn, change)
        ]
        if not changes:
            return
        # A share whose files keep failing must not use up the requests of the same others each time.
        random.shuffle(changes)
        with httpx.Client(
            timeout=30.0,
            follow_redirects=True,
            headers=BROWSER_HEADERS,
            transport=transport,
            event_hooks={"request": [count]},
        ) as client:
            sessions = _Sessions(client, {change.symbol for change in changes})
            for change in changes:
                if stop.is_set() or not _allowed(config, conn):
                    return
                try:
                    days = _find_change(sessions, change)
                except _Unreadable as exc:
                    log.info("Looking for a missed ISIN change will be tried again: %s", exc)
                    continue
                errors: list[str] = []
                if days is not None:
                    if requests_left < _ANNOUNCEMENT_REQUESTS:
                        return
                    # Newest first, up to the file that shows both ISINs. Files from before the split
                    # list it too, but only with the old ISIN, and would propose half of the change.
                    day = days[1]
                    while day >= days[0] and not errors:
                        for attempt in range(max_lock_retries + 1):
                            try:
                                result = run_corporate_actions_backfill_job(
                                    config, day, day, http=client
                                )
                                break
                            except JobAlreadyRunning:
                                if attempt == max_lock_retries or stop.wait(lock_retry_seconds):
                                    return
                        errors = result.summary["errors"]
                        if _listed_after_split(conn, change, day):
                            break
                        if day.isoformat() in load_feed_date_set(conn, NO_DATA_DAYS_KEY) and (
                            sessions.isin(change.symbol, day) is not None
                        ):
                            break  # The share traded, so this isn't a holiday: NSE has no such file.
                        day -= timedelta(days=1)
                # NSE may not have published the newest files yet.
                settled = change.first_new_trade < today_ist() - timedelta(days=_MAX_GAP_DAYS)
                if settled and not errors and not _announcement_saved(conn, change):
                    save_feed_date_set(conn, NOTHING_FOUND_KEY, {change.key})
    finally:
        conn.close()
