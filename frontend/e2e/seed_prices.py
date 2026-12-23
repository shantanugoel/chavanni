"""Store deterministic prices for the browser tests' made-up instruments in the temporary database."""

from __future__ import annotations

import sqlite3
import sys
from datetime import timedelta

from chavanni.core.clock import today_ist


def _seed_rate(conn: sqlite3.Connection, ticker: str, as_of: str, rate: str) -> None:
    row = conn.execute(
        "SELECT id FROM instruments WHERE kind = 'fx_rate' AND ticker = ?", (ticker,)
    ).fetchone()
    instrument_id = (
        row[0]
        if row
        else conn.execute(
            "INSERT INTO instruments (kind, ticker, name) VALUES ('fx_rate', ?, ?)",
            (ticker, f"{ticker} exchange rate"),
        ).lastrowid
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO prices
            (instrument_id, as_of, source, price, prev_close, currency)
        VALUES (?, ?, 'frankfurter_ecb', ?, NULL, 'INR')
        """,
        (instrument_id, as_of, rate),
    )


def main() -> None:
    db_path = sys.argv[1]
    pairs = [arg.split("=", 1) for arg in sys.argv[2:]]
    conn = sqlite3.connect(db_path)
    try:
        today = today_ist()
        # "T=110,120" stores 110 for yesterday and 120 for today.
        for ticker, prices in pairs:
            # "fx:USD=92.80" (today) or "fx:USD@2026-04-10=85" stores an ECB rate in INR.
            if ticker.startswith("fx:"):
                code, _, on = ticker.removeprefix("fx:").partition("@")
                _seed_rate(conn, f"{code}INR", on or today.isoformat(), prices)
                continue
            row = conn.execute("SELECT id FROM instruments WHERE ticker = ?", (ticker,)).fetchone()
            if row is None:
                raise SystemExit(f"Instrument {ticker} was not imported")
            for days_ago, price in enumerate(reversed(prices.split(","))):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO prices
                        (instrument_id, as_of, source, price, prev_close, currency)
                    VALUES (?, ?, 'manual', ?, NULL, 'INR')
                    """,
                    (int(row[0]), (today - timedelta(days=days_ago)).isoformat(), price),
                )
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
