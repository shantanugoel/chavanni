"""Fetch prices and history for instruments that matter but have no stored prices (#29).

One function, `instruments_needing_prices()`, answers the question: instruments with ledger events
and no daily price row yet. Web actions (imports, manual add, event edits, undo) schedule a single
background worker when that set is non-empty; the CLI import command runs the same refresh in the
foreground after printing the committed line. Failures are recorded/logged and never change the
import's exit status.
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

_state_lock = threading.Lock()
_running = False
_pending = False
_worker_thread: threading.Thread | None = None
_exec_lock = threading.Lock()


def instruments_needing_prices(conn: sqlite3.Connection) -> list[int]:
    """Instrument ids that have ledger events and no stored daily price yet."""
    rows = conn.execute(
        """
        SELECT DISTINCT le.instrument_id
        FROM ledger_events le
        JOIN instruments i ON i.id = le.instrument_id
        WHERE i.kind IN ('mutual_fund', 'equity', 'etf', 'sgb')
          AND NOT EXISTS (
              SELECT 1 FROM prices p WHERE p.instrument_id = le.instrument_id
          )
        ORDER BY le.instrument_id
        """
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


def refresh_missing_prices(
    conn: sqlite3.Connection,
    config: Config,
    *,
    http: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch prices/history for every instrument that has events but no stored price."""
    with _exec_lock:
        ids = instruments_needing_prices(conn)
        if not ids:
            return {"instruments": [], "results": {}, "errors": {}}
        return refresh_instruments(conn, config, ids, http=http)


def _worker_loop(config: Config) -> None:
    global _running, _pending, _worker_thread
    while True:
        conn: sqlite3.Connection | None = None
        try:
            config.ensure_dirs()
            conn = connect_rw(config.db_path)
            result = refresh_missing_prices(conn, config)
            if result["errors"]:
                log.warning("Immediate price refresh had errors: %s", result["errors"])
        except Exception:
            # Never let a background price fetch affect the already-committed action or the process.
            log.warning("Immediate price refresh failed", exc_info=True)
        finally:
            if conn is not None:
                conn.close()
        with _state_lock:
            if not _pending:
                _running = False
                _worker_thread = None
                return
            _pending = False


def schedule_price_refresh(config: Config) -> threading.Thread | None:
    """Start one background refresh; if one is already running, queue one more run."""
    global _running, _pending, _worker_thread
    with _state_lock:
        if _running:
            _pending = True
            return _worker_thread
        _running = True
        _pending = False
        thread = threading.Thread(
            target=_worker_loop,
            args=(config,),
            name="chavanni-price-refresh",
            daemon=True,
        )
        _worker_thread = thread
    thread.start()
    return thread
