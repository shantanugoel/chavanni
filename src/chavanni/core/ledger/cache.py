"""Process-wide ledger cache invalidated by SQLite `PRAGMA data_version`.

`load_ledger` parses every event and price into Decimals. Overview, holdings, reconcile, look-through,
income and gains requests all need the same ledger, and the SPA fires many of them in parallel, so
loading it once per DB change (instead of once per request) removes most redundant work.

Invalidation: a dedicated long-lived connection polls `PRAGMA data_version`, which SQLite guarantees
changes whenever ANY other connection (this process or another, e.g. the scheduler container)
commits to the database. Writes from request handlers use their own connections, so they are
detected too.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import date
from pathlib import Path

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import connect_rw
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.models import Ledger

_MAX_ENTRIES = 4


class LedgerCache:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._version: int | None = None
        self._entries: dict[date, Ledger] = {}

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = connect_rw(self._db_path)
        return self._conn

    def get(self, as_of: date | None = None) -> Ledger:
        """Return a shared, read-only Ledger for `as_of` (default today in IST)."""
        key = as_of or today_ist()
        with self._lock:
            conn = self._connection()
            version = int(conn.execute("PRAGMA data_version").fetchone()[0])
            if version != self._version:
                self._entries.clear()
                self._version = version
            cached = self._entries.get(key)
            if cached is not None:
                return cached
            # One consistent snapshot across all the SELECTs in load_ledger.
            conn.execute("BEGIN")
            try:
                ledger = load_ledger(conn, as_of=key)
            finally:
                conn.execute("COMMIT")
            if len(self._entries) >= _MAX_ENTRIES:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = ledger
            return ledger

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            self._entries.clear()
            self._version = None
