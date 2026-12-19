"""Former ISINs and links between instruments (issue #26).

An instrument keeps its current ISIN in `instruments.isin`; every old ISIN points at it from
`instrument_former_isins`. `resolve_isin` is the one lookup every importer, feed, catalogue and
archive uses, so an old ISIN reaches the same instrument as the new one.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date

from chavanni.core.clock import now_utc

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[A-Z0-9]$", re.ASCII)
FORMER_ISIN_SOURCE_LABELS = {
    "manual": "Entered by hand",
    "nse_bhavcopy": "From the NSE price file",
    "amfi_nav": "From the AMFI NAV file",
    "import": "From an import",
    "link": "Linked from an old ISIN",
}


def clean_isin(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None


def valid_isin_format(value: str) -> bool:
    return bool(ISIN_RE.match(value))


def canonical_instrument_id(conn: sqlite3.Connection, instrument_id: int) -> int:
    """Follow `merged_into_instrument_id` to the surviving instrument."""
    seen: set[int] = set()
    current = int(instrument_id)
    while current not in seen:
        seen.add(current)
        row = conn.execute(
            "SELECT merged_into_instrument_id FROM instruments WHERE id = ?", (current,)
        ).fetchone()
        if row is None or row["merged_into_instrument_id"] is None:
            return current
        current = int(row["merged_into_instrument_id"])
    return current


def resolve_isin_row(conn: sqlite3.Connection, isin: str | None) -> sqlite3.Row | None:
    """The instrument row an ISIN belongs to: its current ISIN, else a former ISIN."""
    code = clean_isin(isin)
    if not code:
        return None
    row = conn.execute(
        "SELECT * FROM instruments WHERE upper(isin) = ? AND merged_into_instrument_id IS NULL",
        (code,),
    ).fetchone()
    if row is not None:
        return row
    # An old instrument row keeps its ISIN in history only; follow any stale direct row too.
    row = conn.execute(
        "SELECT * FROM instruments WHERE upper(isin) = ? ORDER BY merged_into_instrument_id IS NOT NULL, id LIMIT 1",
        (code,),
    ).fetchone()
    if row is not None and row["merged_into_instrument_id"] is None:
        return row
    former = conn.execute(
        "SELECT instrument_id FROM instrument_former_isins WHERE upper(isin) = ? LIMIT 1",
        (code,),
    ).fetchone()
    if former is not None:
        canon = canonical_instrument_id(conn, int(former["instrument_id"]))
        return conn.execute("SELECT * FROM instruments WHERE id = ?", (canon,)).fetchone()
    if row is not None:
        canon = canonical_instrument_id(conn, int(row["id"]))
        return conn.execute("SELECT * FROM instruments WHERE id = ?", (canon,)).fetchone()
    return None


def resolve_isin_id(conn: sqlite3.Connection, isin: str | None) -> int | None:
    row = resolve_isin_row(conn, isin)
    return int(row["id"]) if row is not None else None


def isin_map(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Every current and former ISIN -> its surviving instrument row."""
    out: dict[str, sqlite3.Row] = {}
    rows = conn.execute(
        "SELECT * FROM instruments WHERE isin IS NOT NULL AND trim(isin) != ''"
    ).fetchall()
    by_id = {int(r["id"]): r for r in rows}
    for r in rows:
        code = clean_isin(r["isin"])
        if not code:
            continue
        if r["merged_into_instrument_id"] is None:
            out[code] = r
    for r in conn.execute(
        "SELECT instrument_id, isin FROM instrument_former_isins ORDER BY id"
    ):
        canon = canonical_instrument_id(conn, int(r["instrument_id"]))
        inst = by_id.get(canon)
        if inst is None:
            inst = conn.execute("SELECT * FROM instruments WHERE id = ?", (canon,)).fetchone()
        code = clean_isin(r["isin"])
        if inst is not None and code:
            out[code] = inst
    return out


def former_isins_of(conn: sqlite3.Connection, instrument_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM instrument_former_isins WHERE instrument_id = ? ORDER BY changed_on, id",
        (canonical_instrument_id(conn, instrument_id),),
    ).fetchall()


def instruments_with_isin(conn: sqlite3.Connection, isin: str) -> list[int]:
    row = resolve_isin_row(conn, isin)
    return [int(row["id"])] if row is not None else []


def record_former_isin(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    isin: str,
    changed_on: date,
    source: str,
    link_id: int | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO instrument_former_isins (
            instrument_id, isin, changed_on, source, created_at, link_id
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            instrument_id,
            clean_isin(isin),
            changed_on.isoformat(),
            source,
            now_utc().isoformat(),
            link_id,
        ),
    )
    return int(cur.lastrowid)
