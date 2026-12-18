"""Fetch prices and history for holdings added by a successful import (issue #29).

An import that adds a holding should not stay blank until the nightly sync. The commit path calls
`schedule_import_price_refresh()` after the transaction succeeds; it runs in a daemon thread and
records failures instead of raising, so a slow or offline network never slows down or fails the
import.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Any

import httpx

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.feeds.amfi import sync_amfi_nav
from chavanni.core.feeds.historical_equity import sync_historical_equity_prices
from chavanni.core.feeds.historical_mf import sync_historical_mf_navs
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy
from chavanni.core.ledger.scope import instruments_that_matter

log = logging.getLogger(__name__)


def imported_instrument_ids(conn: sqlite3.Connection, import_file_id: int) -> list[int]:
    """Instruments touched by the events this committed import inserted."""
    rows = conn.execute(
        """
        SELECT DISTINCT instrument_id FROM ledger_events
        WHERE import_file_id = ? AND event_type != 'REVERSAL'
        ORDER BY instrument_id
        """,
        (int(import_file_id),),
    ).fetchall()
    return [int(r[0]) for r in rows]


def _error_text(exc: Exception) -> str:
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def refresh_instruments(
    conn: sqlite3.Connection,
    config: Config,
    instrument_ids: list[int] | set[int] | tuple[int, ...],
    *,
    http: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch the latest price and available history for these instruments.

    Every feed is best-effort: a network failure is returned under `errors` and never raised, so
    this is safe to run after an import or in a background thread. Tests pass a mock `http` client.
    """
    del config  # kept for callers that only have the app config; no files are needed here
    ids = sorted({int(i) for i in instrument_ids})
    empty: dict[str, Any] = {"instruments": [], "results": {}, "errors": {}}
    if not ids:
        return empty
    matter = instruments_that_matter(conn).priced
    ids = [i for i in ids if i in matter]
    if not ids:
        return empty
    rows = conn.execute(
        f"""
        SELECT id, kind, ticker, amfi_code, isin FROM instruments
        WHERE id IN ({','.join('?' for _ in ids)})
        """,
        tuple(ids),
    ).fetchall()
    mf_ids = sorted(
        int(r["id"])
        for r in rows
        if r["kind"] == "mutual_fund" or (r["kind"] == "etf" and r["amfi_code"])
    )
    eq_ids = sorted(
        int(r["id"])
        for r in rows
        if r["kind"] in ("equity", "etf", "sgb")
        and r["ticker"] is not None
        and str(r["ticker"]).strip() != ""
    )
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}

    def _run(key: str, fn: Any) -> None:
        try:
            results[key] = fn()
        except Exception as exc:
            errors[key] = _error_text(exc)

    if mf_ids:
        _run("sync_nav", lambda: sync_amfi_nav(conn, http=http))
        _run(
            "sync_historical_nav",
            lambda: sync_historical_mf_navs(conn, http=http, instrument_ids=mf_ids),
        )
    if eq_ids:
        _run(
            "sync_bhavcopy",
            lambda: sync_nse_bhavcopy(conn, http=http, gap_fill_days=0),
        )
        _run(
            "sync_historical_equity",
            lambda: sync_historical_equity_prices(conn, http=http, instrument_ids=eq_ids),
        )
    return {"instruments": ids, "results": results, "errors": errors}


def refresh_imported_instruments(
    conn: sqlite3.Connection,
    config: Config,
    import_file_id: int,
    *,
    http: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch prices/history for every instrument an import added."""
    ids = imported_instrument_ids(conn, import_file_id)
    return refresh_instruments(conn, config, ids, http=http)


def _refresh_worker(config: Config, import_file_id: int) -> None:
    conn: sqlite3.Connection | None = None
    try:
        config.ensure_dirs()
        conn = connect_rw(config.db_path)
        result = refresh_imported_instruments(conn, config, import_file_id)
        if result["errors"]:
            log.warning(
                "Immediate price refresh after import #%s had errors: %s",
                import_file_id,
                result["errors"],
            )
    except Exception:
        # Never let a background price fetch affect the already-committed import or the process.
        log.warning("Immediate price refresh after import #%s failed", import_file_id, exc_info=True)
    finally:
        if conn is not None:
            conn.close()


def schedule_import_price_refresh(config: Config, import_file_id: int) -> threading.Thread:
    """Start the import price/history refresh in the background and return its thread."""
    thread = threading.Thread(
        target=_refresh_worker,
        args=(config, int(import_file_id)),
        name=f"chavanni-import-prices-{import_file_id}",
        daemon=True,
    )
    thread.start()
    return thread
