"""Each person's answer, per tax year, to "were you resident and ordinarily resident in India?"

Foreign gains and dividends enter an Indian tax estimate only for a year answered "yes". No row
means unanswered, and an answer for one year never stands in for another.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from chavanni.core.db.connect import write_tx


def load_tax_residency(conn: sqlite3.Connection) -> dict[tuple[str, str], bool]:
    """Every saved answer, by (PAN, tax year)."""
    return {
        (str(r["pan"]), str(r["fy"])): bool(r["resident_ordinarily"])
        for r in conn.execute("SELECT pan, fy, resident_ordinarily FROM tax_residency")
    }


def set_tax_residency(
    conn: sqlite3.Connection, pan: str, fy: str, resident_ordinarily: bool | None
) -> None:
    """Save one answer, or clear it with None."""
    from chavanni.core.ledger.engine import fy_bounds

    fy_bounds(fy)
    with write_tx(conn):
        if resident_ordinarily is None:
            conn.execute("DELETE FROM tax_residency WHERE pan = ? AND fy = ?", (pan, fy))
            return
        conn.execute(
            """
            INSERT INTO tax_residency (pan, fy, resident_ordinarily, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(pan, fy) DO UPDATE SET
                resident_ordinarily = excluded.resident_ordinarily,
                updated_at = excluded.updated_at
            """,
            (pan, fy, int(resident_ordinarily), datetime.now(UTC).isoformat()),
        )
