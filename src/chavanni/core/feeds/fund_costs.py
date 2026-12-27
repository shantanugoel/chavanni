"""Published mutual fund expense ratios and exit-load terms (TigZig's copy of the filings).

One public file covers every scheme. All of it is stored and matched on this machine, and the
download never depends on what the ledger holds, so the request says nothing about it.

A damaged, incomplete or much shorter file is refused as a whole and the saved ratios are kept.
A single value that can't be read is stored as missing, never guessed. Exit-load terms are kept
word for word, and a file without their columns still saves the ratios.
"""

from __future__ import annotations

import csv
import gzip
import io
import re
import sqlite3
import tempfile
import zlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import IO

import httpx

from chavanni.core.clock import now_utc, today_ist
from chavanni.core.db.connect import write_tx

FUND_COSTS_URL = "https://api.tigzig.com/mf/v1/download/scheme_details_latest.csv.gz"
_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
_MAX_UNPACKED_BYTES = 200 * 1024 * 1024
# AMFI lists far more schemes than this, so fewer rows mean a cut-off or broken file.
MIN_SCHEMES = 5000
# Far above any expense ratio SEBI allows, in percent: a larger value is a mistake in the file.
_MAX_TER = Decimal("10")
_COLUMNS = ("scheme_code", "isin", "isin2", "ter_date", "ter_regular", "ter_direct", "source")
# Not required: without all of them there are no terms, and the ratios are unaffected.
_TERMS_COLUMNS = ("is_active", "ssd_exit_load", "ssd_doc_date", "ssd_withheld_fields")
_KEPT = "kept saved expense ratios."


def _damaged(why: str) -> RuntimeError:
    return RuntimeError(f"Expense ratio file {why}; {_KEPT}")


def _download(http: httpx.Client | None) -> bytes:
    owns = http is None
    client = (
        http
        if http is not None
        else httpx.Client(
            timeout=60.0,
            follow_redirects=True,
            # Generic User-Agent so the host does not learn this request comes from Chavanni.
            headers={"User-Agent": "Mozilla/5.0"},
        )
    )
    try:
        with client.stream("GET", FUND_COSTS_URL) as resp:
            resp.raise_for_status()
            raw = bytearray()
            for chunk in resp.iter_bytes():
                raw += chunk
                if len(raw) > _MAX_DOWNLOAD_BYTES:
                    raise _damaged(f"is over {_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB")
            return bytes(raw)
    finally:
        if owns:
            client.close()


def _unpack(raw: bytes, out: IO[bytes]) -> None:
    size = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as packed:
            while chunk := packed.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_UNPACKED_BYTES:
                    raise _damaged(f"unpacks to over {_MAX_UNPACKED_BYTES // (1024 * 1024)} MB")
                out.write(chunk)
    except (OSError, EOFError, zlib.error) as exc:
        raise _damaged(f"can't be unpacked ({exc})") from exc


def _ratio(raw: str) -> str | None:
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite() or not 0 < value <= _MAX_TER:
        return None
    return format(value, "f")


def _past_date(raw: str, today: date) -> str | None:
    try:
        value = date.fromisoformat(raw)
    except ValueError:
        return None
    return value.isoformat() if value <= today else None


def _document_date(raw: str, today: date) -> str | None:
    """The day of a scheme document's timestamp, such as `2026-09-01 13:54:38`."""
    try:
        value = datetime.fromisoformat(raw).date()
    except ValueError:
        return None
    return value.isoformat() if value <= today else None


def _terms(record: dict[str, str], today: date) -> tuple[int, str | None, int, str | None]:
    """Whether the scheme is active, its exit-load text, whether that was withheld, and its date."""
    cell = {c: (record[c] or "").strip() for c in _TERMS_COLUMNS}
    # Written as `reason:field,field`.
    withheld = "exit_load" in re.split(r"[:,\s]+", cell["ssd_withheld_fields"])
    text = cell["ssd_exit_load"].replace("\r\n", "\n")
    return (
        int(cell["is_active"].lower() == "true"),
        None if withheld else text or None,
        int(withheld),
        _document_date(cell["ssd_doc_date"], today),
    )


# Saved for a file without the terms columns: downloaded, with nothing filed.
_NO_TERMS = (None, None, 0, None)


def _parse(text: IO[str], today: date) -> list[tuple[str | int | None, ...]]:
    """One row per mutual fund scheme: code, ISINs, Regular and Direct ratio, ratio date, then
    the four values of `_terms`."""
    rows: dict[str, tuple[str | int | None, ...]] = {}
    try:
        reader = csv.DictReader(text)
        missing = [c for c in _COLUMNS if c not in (reader.fieldnames or ())]
        if missing:
            raise _damaged(f"has no {', '.join(missing)} column")
        has_terms = all(c in (reader.fieldnames or ()) for c in _TERMS_COLUMNS)
        for record in reader:
            cell = {c: (record[c] or "").strip() for c in _COLUMNS}
            # The file also lists SEBI's Specialised Investment Funds, which aren't mutual funds.
            if cell["source"] != "MF":
                continue
            code = cell["scheme_code"]
            if not code or code in rows:
                raise _damaged("has a missing or repeated scheme code")
            rows[code] = (
                code,
                cell["isin"].upper() or None,
                cell["isin2"].upper() or None,
                _ratio(cell["ter_regular"]),
                _ratio(cell["ter_direct"]),
                _past_date(cell["ter_date"], today),
                *(_terms(record, today) if has_terms else _NO_TERMS),
            )
    except UnicodeDecodeError as exc:
        raise _damaged("is not valid UTF-8") from exc
    except csv.Error as exc:
        raise _damaged(f"can't be read ({exc})") from exc
    return list(rows.values())


def sync_fund_costs(conn: sqlite3.Connection, http: httpx.Client | None = None) -> dict[str, object]:
    """Download the fund costs file and replace the saved ratios and exit-load terms with it."""
    today = today_ist()
    raw = _download(http)
    with tempfile.TemporaryFile() as unpacked:
        _unpack(raw, unpacked)
        unpacked.seek(0)
        rows = _parse(io.TextIOWrapper(unpacked, encoding="utf-8-sig", newline=""), today)

    with_ratios = sum(1 for r in rows if r[3] and r[4] and r[5])
    fetched_at = now_utc().isoformat()
    with write_tx(conn):
        saved, saved_with_ratios = conn.execute(
            "SELECT COUNT(*), COUNT(ter_regular || ter_direct || ter_date) FROM fund_expense_ratios"
        ).fetchone()
        if len(rows) < MIN_SCHEMES or len(rows) * 2 < saved:
            raise _damaged(f"lists only {len(rows)} mutual fund schemes")
        if with_ratios * 2 < max(MIN_SCHEMES, saved_with_ratios):
            raise _damaged(f"has dated ratios for only {with_ratios} schemes")
        conn.execute("DELETE FROM fund_expense_ratios")
        conn.executemany(
            "INSERT INTO fund_expense_ratios "
            "(scheme_code, isin, isin2, ter_regular, ter_direct, ter_date, is_active, exit_load, "
            "exit_load_withheld, document_date, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*row, fetched_at) for row in rows],
        )

    return {
        "schemes_saved": len(rows),
        "schemes_with_both_ratios": with_ratios,
        "schemes_with_exit_load": sum(1 for r in rows if r[7]),
        # The day of this download: Data Health measures this feed's age from it. Each ratio
        # carries its own date.
        "data_date": today.isoformat(),
    }
