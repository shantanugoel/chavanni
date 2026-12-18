"""Store deterministic prices for the browser tests' made-up instruments in the temporary database."""

from __future__ import annotations

import sqlite3
import sys

from chavanni.core.clock import today_ist


def main() -> None:
    db_path = sys.argv[1]
    pairs = [arg.split("=", 1) for arg in sys.argv[2:]]
    conn = sqlite3.connect(db_path)
    try:
        as_of = today_ist().isoformat()
        for ticker, price in pairs:
            row = conn.execute("SELECT id FROM instruments WHERE ticker = ?", (ticker,)).fetchone()
            if row is None:
                raise SystemExit(f"Instrument {ticker} was not imported")
            conn.execute(
                """
                INSERT OR REPLACE INTO prices
                    (instrument_id, as_of, source, price, prev_close, currency)
                VALUES (?, ?, 'manual', ?, NULL, 'INR')
                """,
                (int(row[0]), as_of, price),
            )
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
