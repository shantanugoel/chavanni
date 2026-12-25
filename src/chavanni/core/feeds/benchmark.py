"""Free Nifty 50 benchmark index historical close sync (mfapi.in TRI primary, Yahoo fallback)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from decimal import Decimal

import httpx

from chavanni.core.benchmark import PRICE_INDEX_SOURCE, TRI_SOURCE
from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.historical_equity import HEADERS, iter_yahoo_chart_closes
from chavanni.core.feeds.historical_mf import parse_mfapi_nav_rows

MFAPI_NIFTY50_URL = "https://api.mfapi.in/mf/120716"  # UTI Nifty 50 Index Fund - Direct Growth (TRI proxy)
NIFTY_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI?range=10y&interval=1d"

# How old the stored total-return prices may be before the price index replaces them: longer than
# a long weekend and a failed download, short enough that the comparison stays close to today.
TRI_KEEP_DAYS = 7


def _parse_benchmark_payload(payload: dict) -> tuple[list[tuple[str, str]], str]:
    """Parse either mfapi.in MF NAV JSON or Yahoo chart JSON into [(iso_date, price_str), ...]."""
    mfapi_rows = [
        (d_iso, str(px.quantize(Decimal("0.0001"))))
        for d_iso, px in parse_mfapi_nav_rows(payload)
    ]
    if mfapi_rows:
        return mfapi_rows, TRI_SOURCE

    result = (payload.get("chart") or {}).get("result") or []
    if result:
        y_rows = [
            (d.isoformat(), str(Decimal(str(round(close_f, 2)))))
            for d, close_f in iter_yahoo_chart_closes(result[0])
        ]
        if y_rows:
            return y_rows, PRICE_INDEX_SOURCE

    return [], "unknown"


def _newest_tri_date(conn: sqlite3.Connection) -> str | None:
    return conn.execute(
        "SELECT MAX(p.as_of) FROM prices p JOIN instruments i ON i.id = p.instrument_id "
        "WHERE i.kind = 'benchmark' AND i.ticker = 'NIFTY50' AND p.source = ?",
        (TRI_SOURCE,),
    ).fetchone()[0]


def sync_nifty_benchmark(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
) -> dict[str, object]:
    """Ensure BENCHMARK:NIFTY50 instrument exists and sync daily Nifty 50 TRI proxy closes.

    The price index is used only when there are no recent total-return prices: one failed download
    must not move the comparison by more than a point and back again the next day.
    """
    own_client = http is None
    client = http or httpx.Client(timeout=30.0, follow_redirects=True, headers=HEADERS)
    rows: list[tuple[str, str]] = []
    source_used = TRI_SOURCE
    last_exc: Exception | None = None

    try:
        for url in (MFAPI_NIFTY50_URL, NIFTY_CHART_URL):
            if url == NIFTY_CHART_URL:
                kept = _newest_tri_date(conn)
                if kept and kept >= (today_ist() - timedelta(days=TRI_KEEP_DAYS)).isoformat():
                    return {"prices_upserted": 0, "source": TRI_SOURCE, "data_date": kept}
            try:
                resp = client.get(url)
                resp.raise_for_status()
                payload = resp.json()
                parsed_rows, parsed_src = _parse_benchmark_payload(payload)
                if parsed_rows:
                    rows = parsed_rows
                    source_used = parsed_src
                    break
            except Exception as exc:
                last_exc = exc
                continue
    finally:
        if own_client:
            client.close()

    if not rows:
        if last_exc is not None:
            raise last_exc
        return {"prices_upserted": 0, "source": source_used, "data_date": None}

    with write_tx(conn):
        row = conn.execute(
            "SELECT id FROM instruments WHERE kind = 'benchmark' AND ticker = 'NIFTY50'"
        ).fetchone()
        if row is None:
            cur = conn.execute(
                """
                INSERT INTO instruments (kind, ticker, exchange, name, currency)
                VALUES ('benchmark', 'NIFTY50', 'NSE', 'Nifty 50 TRI Proxy', 'INR')
                """
            )
            bench_id = int(cur.lastrowid)
        else:
            bench_id = int(row["id"])

        # Remove prices from other sources (index points vs TRI NAVs) and any the download doesn't
        # have (demo prices), so cumulative returns never mix incomparable price scales.
        conn.execute(
            "DELETE FROM prices WHERE instrument_id = ? AND (source != ? OR as_of >= ?)",
            (bench_id, source_used, min(d for d, _ in rows)),
        )
        conn.executemany(
            """
            INSERT INTO prices (instrument_id, as_of, source, price, currency)
            VALUES (?, ?, ?, ?, 'INR')
            ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET
                price = excluded.price
            """,
            [(bench_id, d, source_used, px) for d, px in rows],
        )

    return {"prices_upserted": len(rows), "source": source_used, "data_date": max(d for d, _ in rows)}
