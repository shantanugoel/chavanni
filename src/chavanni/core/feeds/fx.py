"""Daily exchange rates for foreign-currency deposits (Frankfurter primary, Yahoo fallback).

Rates are asked for only while a foreign-currency fixed deposit exists, and always for the full
fixed currency list, so neither service learns which currency is held.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx

from chavanni.core.clock import IST, today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.benchmark import HEADERS
from chavanni.core.fx import (
    ECB_CURRENCIES,
    FX_RATE_KIND,
    FX_SOURCE_BLENDED,
    FX_SOURCE_ECB,
    FX_SOURCE_YAHOO,
    GULF_CURRENCIES,
    fx_ticker,
)

ECB_URL = "https://api.frankfurter.dev/v1/{start}..?base=EUR&symbols=" + ",".join(
    ("INR", *(c for c in ECB_CURRENCIES if c != "EUR"))
)
GULF_URL = (
    "https://api.frankfurter.dev/v2/rates?from={start}&base=USD&quotes="
    + ",".join(("INR", *GULF_CURRENCIES))
)
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}=X?range={span}&interval=1d"

BACKFILL_START = date(2010, 1, 1)
OVERLAP_DAYS = 10
PRIMARY_MAX_AGE_DAYS = 5
SPIKE_LIMIT = Decimal("0.25")
YAHOO_LIMIT = Decimal("0.10")
YAHOO_ANCHOR_DAYS = 30

Series = dict[str, Decimal]  # ISO date -> rupees for one unit

_ACTIVE_FOREIGN_DEPOSITS = """
    FROM instruments i JOIN ledger_events le ON le.instrument_id = i.id
    WHERE i.kind = 'fixed_deposit' AND i.currency != 'INR' AND le.event_type != 'REVERSAL'
      AND NOT EXISTS (
          SELECT 1 FROM ledger_events r
          WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
      )
"""


def foreign_deposit_currencies(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT DISTINCT i.currency" + _ACTIVE_FOREIGN_DEPOSITS)}


def has_foreign_deposit(conn: sqlite3.Connection) -> bool:
    return bool(foreign_deposit_currencies(conn))


def _latest_stored(
    conn: sqlite3.Connection, currency: str, source: str | None = None, before: str | None = None
) -> tuple[str, Decimal] | None:
    row = conn.execute(
        """
        SELECT p.as_of, p.price FROM prices p JOIN instruments i ON i.id = p.instrument_id
        WHERE i.kind = ? AND i.ticker = ?
          AND (? IS NULL OR p.source = ?) AND (? IS NULL OR p.as_of < ?)
        ORDER BY p.as_of DESC LIMIT 1
        """,
        (FX_RATE_KIND, fx_ticker(currency), source, source, before, before),
    ).fetchone()
    return (str(row[0]), Decimal(str(row[1]))) if row else None


def held_rates_date(conn: sqlite3.Connection) -> date | None:
    """Oldest of the latest stored rate dates of the held currencies; None if one has no rate."""
    dates: list[str] = []
    for currency in foreign_deposit_currencies(conn):
        latest = _latest_stored(conn, currency)
        if latest is None:
            return None
        dates.append(latest[0])
    return date.fromisoformat(min(dates)) if dates else None


def _get_json(client: httpx.Client, url: str) -> object:
    resp = client.get(url)
    resp.raise_for_status()
    return json.loads(resp.text, parse_float=Decimal, parse_int=Decimal)


def _positive(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def _cross(inr: object, unit: object) -> Decimal:
    """INR per unit from two rates against a third currency; NaN marks an unusable pair."""
    if not (_positive(inr) and _positive(unit)):
        return Decimal("NaN")
    return inr / unit


def _fetch_ecb(client: httpx.Client, start: date) -> dict[str, Series]:
    payload = _get_json(client, ECB_URL.format(start=start.isoformat()))
    out: dict[str, Series] = {c: {} for c in ECB_CURRENCIES}
    for day, rates in payload["rates"].items():
        for currency in ECB_CURRENCIES:
            unit = Decimal(1) if currency == "EUR" else rates.get(currency)
            if unit is not None:
                out[currency][day] = _cross(rates.get("INR"), unit)
    return out


def _fetch_gulf(client: httpx.Client, start: date) -> dict[str, Series]:
    payload = _get_json(client, GULF_URL.format(start=start.isoformat()))
    by_date: dict[str, dict[str, object]] = {}
    for row in payload:
        by_date.setdefault(row["date"], {})[row["quote"]] = row["rate"]
    out: dict[str, Series] = {c: {} for c in GULF_CURRENCIES}
    for day, rates in by_date.items():
        for currency in GULF_CURRENCIES:
            if currency in rates:
                out[currency][day] = _cross(rates.get("INR"), rates[currency])
    return out


def _fetch_yahoo(client: httpx.Client, currency: str, span: str) -> Series:
    payload = _get_json(client, YAHOO_URL.format(ticker=fx_ticker(currency), span=span))
    result = payload["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    return {
        datetime.fromtimestamp(int(ts), tz=IST).date().isoformat(): close
        for ts, close in zip(result["timestamp"], closes, strict=False)
        if ts is not None and close is not None
    }


def _off(value: Decimal, reference: Decimal, limit: Decimal) -> bool:
    return abs(value - reference) > limit * reference


def _clean(series: Series, today: date, previous: Decimal | None) -> tuple[Series, int]:
    """Drop unusable values, future dates and isolated spikes; return (accepted, rejected)."""
    usable = [
        (day, value)
        for day, value in sorted(series.items())
        if _positive(value) and date.fromisoformat(day) <= today
    ]
    out: Series = {}
    for n, (day, value) in enumerate(usable):
        if (
            previous is not None
            and _off(value, previous, SPIKE_LIMIT)
            and (n + 1 == len(usable) or _off(value, usable[n + 1][1], SPIKE_LIMIT))
        ):
            continue
        out[day] = previous = value.quantize(Decimal("0.000001"))
    return out, len(series) - len(out)


def _yahoo_span(conn: sqlite3.Connection, group: tuple[str, ...], today: date) -> str:
    latest = [_latest_stored(conn, c) for c in group]
    if any(row is None for row in latest):
        return "10y"
    age = (today - date.fromisoformat(min(row[0] for row in latest if row))).days
    return "1mo" if age <= 25 else "1y" if age <= 360 else "10y"


def _sync_group(
    conn: sqlite3.Connection,
    client: httpx.Client,
    group: tuple[str, ...],
    source: str,
    fetch,
    today: date,
) -> tuple[dict[str, Series], dict[str, Series], int, Exception | None]:
    """Network only: (primary rates, Yahoo rates, rejected count, error) for one currency group."""
    stored = {c: _latest_stored(conn, c, source) for c in group}
    start = BACKFILL_START
    if all(stored.values()):
        oldest = min(row[0] for row in stored.values() if row)
        start = date.fromisoformat(oldest) - timedelta(days=OVERLAP_DAYS)
    primary: dict[str, Series] = {}
    rejected = 0
    error: Exception | None = None
    try:
        for currency, series in fetch(client, start).items():
            before = _latest_stored(conn, currency, source, before=start.isoformat())
            accepted, bad = _clean(series, today, before[1] if before else None)
            rejected += bad
            if accepted:
                primary[currency] = accepted
        if not primary:
            raise ValueError(f"No usable rates from {source}.")
    except Exception as exc:
        error = exc

    newest = max((max(s) for s in primary.values()), default=None)
    stale = newest is None or (today - date.fromisoformat(newest)).days > PRIMARY_MAX_AGE_DAYS
    yahoo: dict[str, Series] = {}
    if error is None and not stale:
        return primary, yahoo, rejected, None

    span = _yahoo_span(conn, group, today)
    for currency in group:
        anchor = stored[currency]
        if currency in primary:
            day = max(primary[currency])
            anchor = (day, primary[currency][day])
        try:
            series = _fetch_yahoo(client, currency, span)
            if anchor:
                series = {d: v for d, v in series.items() if d > anchor[0]}
            previous = anchor[1] if anchor else None
            accepted, bad = _clean(series, today, previous)
            if anchor and (today - date.fromisoformat(anchor[0])).days <= YAHOO_ANCHOR_DAYS:
                near = {d: v for d, v in accepted.items() if not _off(v, anchor[1], YAHOO_LIMIT)}
                bad += len(accepted) - len(near)
                accepted = near
            rejected += bad
            if accepted:
                yahoo[currency] = accepted
        except Exception as exc:
            error = error or exc
    return primary, yahoo, rejected, error


def _instrument_id(conn: sqlite3.Connection, currency: str) -> int:
    ticker = fx_ticker(currency)
    row = conn.execute(
        "SELECT id FROM instruments WHERE kind = ? AND ticker = ?", (FX_RATE_KIND, ticker)
    ).fetchone()
    if row is not None:
        return int(row[0])
    cur = conn.execute(
        "INSERT INTO instruments (kind, ticker, name, currency) VALUES (?, ?, ?, 'INR')",
        (FX_RATE_KIND, ticker, f"{currency} to INR exchange rate"),
    )
    return int(cur.lastrowid)


_UPSERT = """
    INSERT INTO prices (instrument_id, as_of, source, price, currency)
    VALUES (?, ?, ?, ?, 'INR')
    ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET price = excluded.price
"""


def _store(
    conn: sqlite3.Connection, currency: str, source: str, primary: Series, yahoo: Series
) -> int:
    iid = _instrument_id(conn, currency)
    conn.executemany(_UPSERT, [(iid, d, source, str(v)) for d, v in primary.items()])
    covered = conn.execute(
        "SELECT MAX(as_of) FROM prices WHERE instrument_id = ? AND source = ?", (iid, source)
    ).fetchone()[0]
    conn.execute(
        "DELETE FROM prices WHERE instrument_id = ? AND source = ? AND as_of <= ?",
        (iid, FX_SOURCE_YAHOO, covered),
    )
    extra = [
        (iid, d, FX_SOURCE_YAHOO, str(v))
        for d, v in yahoo.items()
        if covered is None or d > covered
    ]
    conn.executemany(_UPSERT, extra)
    return len(primary) + len(extra)


def sync_fx_rates(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
) -> dict[str, object]:
    """Sync INR rates of every supported currency; does nothing without a foreign-currency FD."""
    if not has_foreign_deposit(conn):
        return {
            "skipped": True,
            "reason": "No foreign-currency fixed deposit.",
            "prices_upserted": 0,
            "data_date": None,
            "source": None,
            "rejected": 0,
        }
    today = today_ist()
    client = http or httpx.Client(timeout=90.0, follow_redirects=True, headers=HEADERS)
    fetched = []
    try:
        for group, source, fetch in (
            (ECB_CURRENCIES, FX_SOURCE_ECB, _fetch_ecb),
            (GULF_CURRENCIES, FX_SOURCE_BLENDED, _fetch_gulf),
        ):
            fetched.append((group, source, _sync_group(conn, client, group, source, fetch, today)))
    finally:
        if http is None:
            client.close()

    errors = {source: error for _, source, (_, _, _, error) in fetched if error is not None}
    if not any(primary or yahoo for _, _, (primary, yahoo, _, _) in fetched) and errors:
        raise next(iter(errors.values()))

    upserted = rejected = 0
    sources: set[str] = set()
    with write_tx(conn):
        for group, source, (primary, yahoo, bad, _) in fetched:
            rejected += bad
            if primary:
                sources.add(source)
            if yahoo:
                sources.add(FX_SOURCE_YAHOO)
            for currency in group:
                if currency in primary or currency in yahoo:
                    upserted += _store(
                        conn, currency, source, primary.get(currency, {}), yahoo.get(currency, {})
                    )

    data_date = held_rates_date(conn)
    out: dict[str, object] = {
        "prices_upserted": upserted,
        "data_date": data_date.isoformat() if data_date else None,
        "source": ", ".join(sorted(sources)),
        "rejected": rejected,
    }
    if errors:
        out["errors"] = {s: f"{type(e).__name__}: {e}" for s, e in errors.items()}
    return out
