"""31-Jan-2018 fair-market values for listed shares and equity ETFs/units (issue #24).

The compact shipped file `chavanni/data/fmv_2018_01_31.csv` was built from the two official
exchange bhavcopy files for 31 January 2018 by `scripts/build_fmv_2018.py`, with its source, date
and rule in its header. The rule is in docs/tax-rules.md#grandfathering-31-jan-2018: the highest
price quoted that day, lower of the NSE and BSE highs for a dual listing (not verified), never a
BSE 6xxxxx code, and only shares and equity ETFs/units.

A share whose face value changed after 31 January 2018 often has a new ISIN: the last digit before
the check digit is one higher, with a recomputed check digit. Only that exact immediate predecessor
present in the official list is mapped; anything else stays missing and the user can enter a value.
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


def isin_check_digit(isin_without_check: str) -> str:
    """The ISIN check digit (Luhn over letters as numbers) for the first 11 characters."""
    digits = []
    for ch in isin_without_check.upper():
        if ch.isdigit():
            digits.append(ch)
        elif "A" <= ch <= "Z":
            digits.append(str(ord(ch) - 55))
        else:
            raise ValueError(f"Invalid ISIN character {ch!r}")
    total = 0
    for i, digit in enumerate(reversed("".join(digits))):
        n = int(digit)
        if i % 2 == 0:
            n *= 2
        total += n // 10 + n % 10
    return str((10 - total % 10) % 10)


def _valid_isin(isin: str) -> bool:
    if len(isin) != 12 or not isin.isascii():
        return False
    if not isin[:2].isalpha() or not isin[2:].isalnum():
        return False
    try:
        return isin_check_digit(isin[:11]) == isin[11]
    except ValueError:
        return False


def predecessor_isin(isin: str) -> str | None:
    """The immediate earlier security ISIN when the last digit before its check digit is one less.

    A split or face-value change often gives a share a new ISIN this way (for example HDFC Bank
    INE040A01026 -> INE040A01034). Returns None when the ISIN is not valid or cannot step back.
    """
    isin = isin.strip().upper()
    if not _valid_isin(isin):
        return None
    last = isin[10]
    if not last.isdigit() or last == "0":
        return None
    body = isin[:10] + str(int(last) - 1)
    return body + isin_check_digit(body)


def listed_fmv_for_isin(isin: str | None) -> tuple[Decimal, str, str | None] | None:
    """(FMV, source, old_isin_if_mapped) for an ISIN from the shipped list, or None.

    Exact ISIN match first. A changed ISIN is matched only to the exact immediate predecessor
    present in the official list; when there is none the value stays missing (never guessed).
    """
    if not isin:
        return None
    key = str(isin).strip().upper()
    table = listed_fmv_2018()
    found = table.get(key)
    if found is not None:
        return found[0], found[1], None
    old = predecessor_isin(key)
    if old is not None:
        found = table.get(old)
        if found is not None:
            return found[0], found[1], old
    return None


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
