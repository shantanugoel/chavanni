"""31-Jan-2018 fair-market values for listed shares and equity ETFs/units (issue #24).

The compact shipped file `chavanni/data/fmv_2018_01_31.csv` was built from the two official
exchange bhavcopy files for 31 January 2018 by `scripts/build_fmv_2018.py`, with its source, date
and rule in its header. The rule is in docs/tax-rules.md#grandfathering-31-jan-2018: the highest
price quoted that day, lower of the NSE and BSE highs for a dual listing (not verified), never a
BSE 6xxxxx code, and only shares and equity ETFs/units.

The lookup uses the exact ISIN only. A share or fund whose ISIN changed after 31 January 2018
(split, face-value change or reclassification) gets no value from the old ISIN: the old price may
be per old share or belong to another scheme. It stays missing and the user can enter a value per
share as counted in the recorded transactions.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import sqlite3
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from importlib import resources

from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.isin_history import (
    instrument_group_ids,
    stored_instrument_on_date,
)

FMV_DATA_FILE = "fmv_2018_01_31.csv"
# SHA-256 of the shipped CSV. The build script prints it when rebuilding the file; the test suite
# compares it with the bytes in the package. Any mismatch or read/parse error disables the whole
# list, never part of it.
FMV_DATA_SHA256 = "dc03c3427f8ba83579c7511accdefb726fe1191747e3568874ed94feede7c855"
USER_SOURCE = "user"
EXCHANGE_SOURCES = frozenset({"nse_bse_low", "nse_high", "bse_high"})
DUAL_LISTING_VALUE_NOTE = (
    "Not verified: the 31-Jan-2018 value is the lower of the NSE and BSE highs. "
    "(docs/tax-rules.md#grandfathering-31-jan-2018)"
)
USER_VALUE_NOTE = "31-Jan-2018 value entered by you."

_SOURCE_LABELS = {
    USER_SOURCE: "Entered by you",
    "nse_bse_low": "NSE and BSE highs, 31 Jan 2018 (not verified)",
    "nse_high": "NSE high, 31 Jan 2018",
    "bse_high": "BSE high, 31 Jan 2018",
}


log = logging.getLogger(__name__)


def _read_shipped_bytes() -> bytes:
    """Read the shipped CSV bytes from the package data directory."""
    return resources.files("chavanni").joinpath("data", FMV_DATA_FILE).read_bytes()


@lru_cache(maxsize=1)
def listed_fmv_2018() -> dict[str, tuple[Decimal, str]]:
    """The shipped ISIN -> (31-Jan-2018 FMV, source) table, read once.

    The file is checked against ``FMV_DATA_SHA256`` before anything is parsed, and every row must
    be valid. On any read, checksum or parse error the whole list is ignored (no partial values),
    one clear error is logged, and every lot stays missing while pages keep working.
    """
    try:
        data = _read_shipped_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != FMV_DATA_SHA256:
            raise ValueError(
                f"SHA-256 mismatch: expected {FMV_DATA_SHA256}, got {digest}"
            )
        text = data.decode("utf-8")
        rows = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
        reader = csv.DictReader(io.StringIO("\n".join(rows)))
        if reader.fieldnames != ["isin", "fmv", "source"]:
            raise ValueError("unexpected CSV header")
        out: dict[str, tuple[Decimal, str]] = {}
        for row in reader:
            if set(row) != {"isin", "fmv", "source"} or any(v is None for v in row.values()):
                raise ValueError("malformed CSV row")
            isin = row["isin"].strip().upper()
            if len(isin) != 12 or not isin.isascii() or not isin.isalnum():
                raise ValueError(f"invalid ISIN {row['isin']!r}")
            if isin in out:
                raise ValueError(f"duplicate ISIN {isin}")
            raw_fmv = row["fmv"].strip()
            try:
                fmv = Decimal(raw_fmv)
            except InvalidOperation as exc:
                raise ValueError(f"invalid value {raw_fmv!r} for {isin}") from exc
            if not fmv.is_finite() or fmv <= 0:
                raise ValueError(f"non-positive or non-finite value {raw_fmv!r} for {isin}")
            source = row["source"].strip()
            if source not in EXCHANGE_SOURCES:
                raise ValueError(f"unknown source {source!r} for {isin}")
            out[isin] = (fmv, source)
        return out
    except Exception as exc:  # noqa: BLE001 - any damage must disable the whole list
        log.error(
            "31-Jan-2018 value list %s could not be used (%s); no values from it will be "
            "used and every lot stays without a shipped value.",
            FMV_DATA_FILE,
            exc,
        )
        return {}


def listed_fmv_for_isin(isin: str | None) -> tuple[Decimal, str] | None:
    """(FMV, source) for an exactly matching ISIN from the shipped list, or None.

    No predecessor, name or ticker matching: a changed ISIN stays missing (never guessed).
    """
    if not isin:
        return None
    return listed_fmv_2018().get(str(isin).strip().upper())



def unverified_rule_note(note: str | None) -> str | None:
    """The not-verified part of a row/option note, without the 'entered by you' sentence."""
    if not note:
        return None
    cleaned = note.replace(USER_VALUE_NOTE, "").strip()
    return cleaned or None


def fmv_2018_value_allowed(ledger, instrument_id: int) -> tuple[bool, str | None]:
    """Whether the 31-Jan-2018 value rule applies to this instrument, and why not if it doesn't.

    Listed shares/trust units and equity-oriented ETFs/funds are eligible; gold/debt funds,
    SGBs, EPF/PPF and custom assets are not.
    """
    inst = ledger.instruments.get(instrument_id)
    if inst is None:
        return False, "Instrument not found."
    from chavanni.core.tax.fund_class import requires_manual_tax

    if requires_manual_tax(inst.kind, inst.isin):
        return False, (
            "The 31-Jan-2018 value applies only to listed shares, equity ETFs/funds and "
            "REIT/InvIT units; the app has no checked tax rule for this bond or custom asset."
        )
    kind = inst.effective_kind
    if kind in ("equity", "reit", "invit", "business_trust"):
        return True, None
    if kind in ("mutual_fund", "etf"):
        from chavanni.core.ledger.engine import scheme_class_on

        decision = scheme_class_on(ledger, instrument_id, ledger.as_of)
        if decision.basis == "equity_oriented":
            return True, None
        # Without an AMFI category the classifier guesses specified_mf (the tax-safe default).
        # For a plain equity-looking ETF/fund, still allow the value's form; reject names that
        # clearly name a non-equity or foreign fund.
        text = f"{inst.name} {inst.ticker or ''} {inst.category or ''} {inst.sub_category or ''}".lower()
        non_equity_words = (
            "gold",
            "silver",
            "liquid",
            "debt",
            "bond",
            "gilt",
            "g-sec",
            "gsec",
            "overnight",
            "treasury",
            "sovereign",
            "sgb",
            "international",
            "overseas",
            "foreign",
            "global",
            "nasdaq",
            "hang seng",
            "s&p",
            "dow jones",
            "ftse",
            "nikkei",
            "china",
            "japan",
        )
        if decision.source == "guess" and not any(w in text for w in non_equity_words):
            return True, None
        return False, (
            "The 31-Jan-2018 value applies only to listed shares, equity ETFs/funds and "
            "REIT/InvIT units; this instrument is not equity-oriented."
        )
    return False, (
        "The 31-Jan-2018 value applies only to listed shares, equity ETFs/funds and "
        "REIT/InvIT units."
    )

def format_fmv_value(value: Decimal) -> str:
    """Plain decimal text for a per-share value, keeping every entered decimal (at least 2)."""
    text = format(value, "f")
    whole, dot, frac = text.partition(".")
    if not dot:
        return f"{whole}.00"
    if len(frac) < 2:
        return f"{whole}.{frac.ljust(2, '0')}"
    return text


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
    """Store the 31-Jan-2018 value the user entered. Price syncs and import undo never overwrite it.

    Linked shares have one value for the ISIN the share had on 31 Jan 2018; setting or clearing
    works on the whole linked group, never one stored id (issue #26, B3/B6).
    """
    from datetime import date

    target = stored_instrument_on_date(conn, int(instrument_id), date(2018, 1, 31))
    group = instrument_group_ids(conn, int(instrument_id))
    with write_tx(conn):
        conn.execute(
            "DELETE FROM nav_2018_01_31 WHERE instrument_id IN ("
            + ",".join("?" for _ in group)
            + ") AND source = ?",
            (*group, USER_SOURCE),
        )
        conn.execute(
            """
            INSERT INTO nav_2018_01_31 (instrument_id, fmv, source)
            VALUES (?, ?, ?)
            ON CONFLICT(instrument_id, source) DO UPDATE
            SET fmv = excluded.fmv
            """,
            (target, format(fmv, "f"), USER_SOURCE),
        )


def clear_user_fmv_2018(conn: sqlite3.Connection, instrument_id: int) -> bool:
    """Remove only the user's rows across the linked group, leaving stored/official values."""
    group = instrument_group_ids(conn, int(instrument_id))
    with write_tx(conn):
        cur = conn.execute(
            "DELETE FROM nav_2018_01_31 WHERE instrument_id IN ("
            + ",".join("?" for _ in group)
            + ") AND source = ?",
            (*group, USER_SOURCE),
        )
        return cur.rowcount > 0
