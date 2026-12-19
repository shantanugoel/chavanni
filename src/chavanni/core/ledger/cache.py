"""Process-wide ledger cache that only rebuilds when a ledger-affecting table changes.

`load_ledger` parses every event and price into Decimals. Overview, holdings, reconcile, look-through,
income and gains requests all need the same ledger, and MCP inside the web app uses the same cache.

Invalidation is table-aware (issue #29). SQLite `PRAGMA data_version` changes when ANY connection,
in this process or another (for example the scheduler), commits to the database. Writes to tables
that cannot change a cached ledger result (sessions, job_runs, app_settings, dismissed_notes,
secrets, tokens, passkeys, recovery keys, bootstrap tokens, import_file_coverage) therefore do not
clear the entries. When `data_version` changes, a fingerprint of exactly the tables `load_ledger`
reads is compared: the entries are cleared only when that content changed.

Tables whose content can change a cached ledger result (all read by `load_ledger`):
`pans`, `accounts`, `account_links`, `instruments`, `ledger_events`, `corporate_actions`,
`prices`, `scheme_classification`, `nav_2018_01_31`, `statement_snapshots`, `import_files`,
`mf_portfolio_holdings`, `statement_account_lists`, `instrument_links`.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import date
from pathlib import Path
from typing import Any

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import connect_rw
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.models import Ledger
from chavanni.core.ledger.scope import instruments_that_matter

_MAX_ENTRIES = 4

# Exactly the tables load_ledger() reads. Keep sorted for a stable fingerprint.
RESULT_TABLES: tuple[str, ...] = (
    "accounts",
    "account_links",
    "corporate_actions",
    "import_files",
    "instruments",
    "instrument_links",
    "ledger_events",
    "mf_portfolio_holdings",
    "nav_2018_01_31",
    "pans",
    "prices",
    "scheme_classification",
    "statement_snapshots",
    "statement_account_lists",
)


def _hash_query(
    h: Any, conn: sqlite3.Connection, table: str, sql: str, params: tuple[object, ...]
) -> None:
    h.update(table.encode("utf-8"))
    h.update(b"\x00")
    for row in conn.execute(sql, params):
        h.update(repr(tuple(row)).encode("utf-8", "backslashreplace"))
        h.update(b"\x1e")
    h.update(b"\x1f")


def _fingerprint(conn: sqlite3.Connection) -> bytes:
    """A content fingerprint of the tables that can change a cached ledger result.

    Row content is hashed (not only row counts or max ids) so an UPDATE that changes a price,
    label, status or metadata is detected. For instrument-keyed tables only the rows load_ledger
    can read are hashed: a price for an unheld instrument cannot change a cached figure, and
    keeping it out lets a large legacy database's unheld prices be skipped cheaply.
    """
    matter = instruments_that_matter(conn)
    loaded = sorted(matter.loaded)
    priced = sorted(matter.priced)
    loaded_in = f"({','.join('?' for _ in loaded)})" if loaded else "(NULL)"
    priced_in = f"({','.join('?' for _ in priced)})" if priced else "(NULL)"
    loaded_p = tuple(loaded)
    priced_p = tuple(priced)
    h = hashlib.sha256()
    _hash_query(h, conn, "accounts", 'SELECT * FROM "accounts" ORDER BY rowid', ())
    _hash_query(h, conn, "account_links", 'SELECT * FROM "account_links" ORDER BY rowid', ())
    _hash_query(
        h, conn, "corporate_actions",
        f'SELECT * FROM "corporate_actions" WHERE instrument_id IN {loaded_in} ORDER BY rowid',
        loaded_p,
    )
    _hash_query(h, conn, "import_files", 'SELECT * FROM "import_files" ORDER BY rowid', ())
    _hash_query(
        h, conn, "instruments",
        f'SELECT * FROM "instruments" WHERE id IN {loaded_in} ORDER BY rowid',
        loaded_p,
    )
    _hash_query(
        h, conn, "instrument_links", 'SELECT * FROM "instrument_links" ORDER BY rowid', ()
    )
    _hash_query(h, conn, "ledger_events", 'SELECT * FROM "ledger_events" ORDER BY rowid', ())
    _hash_query(
        h, conn, "mf_portfolio_holdings",
        f'SELECT * FROM "mf_portfolio_holdings" WHERE scheme_id IN {loaded_in} ORDER BY rowid',
        loaded_p,
    )
    _hash_query(
        h, conn, "nav_2018_01_31",
        f'SELECT * FROM "nav_2018_01_31" WHERE instrument_id IN {loaded_in} ORDER BY rowid',
        loaded_p,
    )
    _hash_query(h, conn, "pans", 'SELECT * FROM "pans" ORDER BY rowid', ())
    _hash_query(
        h, conn, "prices",
        f'SELECT * FROM "prices" WHERE instrument_id IN {priced_in} ORDER BY rowid',
        priced_p,
    )
    _hash_query(
        h, conn, "scheme_classification",
        f'SELECT * FROM "scheme_classification" WHERE instrument_id IN {loaded_in} ORDER BY rowid',
        loaded_p,
    )
    _hash_query(
        h, conn, "statement_snapshots",
        f'SELECT * FROM "statement_snapshots" WHERE instrument_id IN {loaded_in} ORDER BY rowid',
        loaded_p,
    )
    _hash_query(
        h, conn, "statement_account_lists",
        'SELECT * FROM "statement_account_lists" ORDER BY rowid',
        (),
    )
    return h.digest()


def _stat_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_dev, st.st_ino)


class LedgerCache:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._file_identity: tuple[int, int] | None = None
        self._version: int | None = None
        self._fingerprint: bytes | None = None
        self._entries: dict[date, Ledger] = {}

    def _reset_connection(self) -> None:
        conn = self._conn
        self._conn = None
        self._file_identity = None
        self._version = None
        self._fingerprint = None
        self._entries.clear()
        if conn is not None:
            conn.close()

    def _connection(self) -> sqlite3.Connection:
        identity = _stat_identity(self._db_path)
        if identity is None:
            self._reset_connection()
            raise FileNotFoundError(self._db_path)
        if self._conn is not None and identity != self._file_identity:
            self._reset_connection()
        if self._conn is None:
            self._conn = connect_rw(self._db_path)
            self._file_identity = identity
        return self._conn

    def get(self, as_of: date | None = None) -> Ledger:
        """Return a shared, read-only Ledger for `as_of` (default today in IST)."""
        key = as_of or today_ist()
        with self._lock:
            conn = self._connection()
            # One consistent snapshot across the version check, fingerprint and load_ledger.
            conn.execute("BEGIN")
            try:
                version = int(conn.execute("PRAGMA data_version").fetchone()[0])
                if version != self._version:
                    fingerprint = _fingerprint(conn)
                    if fingerprint != self._fingerprint:
                        self._entries.clear()
                        self._fingerprint = fingerprint
                    self._version = version
                cached = self._entries.get(key)
                if cached is None:
                    cached = load_ledger(conn, as_of=key)
                    if len(self._entries) >= _MAX_ENTRIES:
                        self._entries.pop(next(iter(self._entries)))
                    self._entries[key] = cached
            finally:
                conn.execute("COMMIT")
            return cached

    def close(self) -> None:
        with self._lock:
            self._reset_connection()
