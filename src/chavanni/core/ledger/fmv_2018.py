"""31-Jan-2018 fair-market values for listed shares and equity ETFs/units (issue #24).

The compact shipped file `chavanni/data/fmv_2018_01_31.csv` was built from the two official
exchange bhavcopy files for 31 January 2018 by `scripts/build_fmv_2018.py`, with its source, date
and rule in its header. The rule is in docs/tax-rules.md#grandfathering-31-jan-2018: the highest
price quoted that day, lower of the NSE and BSE highs for a dual listing (not verified), never a
BSE 6xxxxx code, and only shares and equity ETFs/units.

The lookup uses the exact ISIN only. A share or fund whose ISIN changed after 31 January 2018
(split, face-value change or reclassification) gets no value from the old ISIN: the old price may
be per old share or belong to another scheme. It stays missing and the user can enter a value per
share as they hold it today.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from decimal import Decimal
from functools import lru_cache
from importlib import resources

from chavanni.core.db.connect import write_tx

FMV_DATA_FILE = "fmv_2018_01_31.csv"
USER_SOURCE = "user"
EXCHANGE_SOURCES = frozenset({"nse_bse_low", "nse_high", "bse_high"})

_SOURCE_LABELS = {
    USER_SOURCE: "Entered by you",
    "nse_bse_low": "NSE and BSE highs, 31 Jan 2018 (not verified)",
    "nse_high": "NSE high, 31 Jan 2018",
    "bse_high": "BSE high, 31 Jan 2018",
}


@lru_cache(maxsize=1)
def listed_fmv_2018() -> dict[str, tuple[Decimal, str]]:
    """The shipped ISIN -> (31-Jan-2018 FMV, source) table, read once."""
    text = (
        resources.files("chavanni").joinpath("data", FMV_DATA_FILE).read_text(encoding="utf-8")
    )
    rows = (line for line in text.splitlines() if line.strip() and not line.startswith("#"))
    out: dict[str, tuple[Decimal, str]] = {}
    for row in csv.DictReader(io.StringIO("\n".join(rows))):
        out[row["isin"].strip().upper()] = (Decimal(row["fmv"]), row["source"].strip())
    return out


def listed_fmv_for_isin(isin: str | None) -> tuple[Decimal, str] | None:
    """(FMV, source) for an exactly matching ISIN from the shipped list, or None.

    No predecessor, name or ticker matching: a changed ISIN stays missing (never guessed).
    """
    if not isin:
        return None
    return listed_fmv_2018().get(str(isin).strip().upper())


def fmv_2018_source_label(source: str | None) -> str | None:
    """Plain-language source of a stored 31-Jan-2018 value."""
    if not source:
        return None
    if source in _SOURCE_LABELS:
        return _SOURCE_LABELS[source]
    if source.endswith("_seed"):
        return "Recorded 31 Jan 2018 value"
    return "Recorded 31 Jan 2018 value"


def set_user_fmv_2018(conn: sqlite3.Connection, instrument_id: int, fmv: Decimal) -> None:
    """Store the 31-Jan-2018 value the user entered. Price syncs and import undo never overwrite it."""
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO nav_2018_01_31 (instrument_id, fmv, source)
            VALUES (?, ?, ?)
            ON CONFLICT(instrument_id) DO UPDATE
            SET fmv = excluded.fmv, source = excluded.source
            """,
            (instrument_id, format(fmv, "f"), USER_SOURCE),
        )


def clear_user_fmv_2018(conn: sqlite3.Connection, instrument_id: int) -> bool:
    """Remove the value the user entered, falling back to any stored or official value."""
    with write_tx(conn):
        cur = conn.execute(
            "DELETE FROM nav_2018_01_31 WHERE instrument_id = ? AND source = ?",
            (instrument_id, USER_SOURCE),
        )
        return cur.rowcount > 0
