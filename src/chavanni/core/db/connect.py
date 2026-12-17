"""SQLite WAL connection helpers for Chavanni."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

SCHEMA_VERSION = 4


class SchemaVersionError(RuntimeError):
    """Raised when the database user_version does not match code expectations."""


def _configure_common(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")


def verify_schema_version(conn: sqlite3.Connection) -> None:
    row = conn.execute("PRAGMA user_version").fetchone()
    version = int(row[0]) if row is not None else 0
    if version != SCHEMA_VERSION:
        raise SchemaVersionError(
            f"Database user_version is {version}, expected {SCHEMA_VERSION}. Run `chavanni migrate`."
        )


def connect_rw(db_path: Path, *, check_version: bool = True) -> sqlite3.Connection:
    """Open a read-write SQLite connection with explicit transaction management."""
    # check_same_thread=False is safe here because each request/job owns its connection
    # exclusively, even when AnyIO dispatches FastAPI dependency setup & handler across pool threads.
    conn = sqlite3.connect(
        str(db_path),
        isolation_level=None,
        timeout=5.0,
        check_same_thread=False,
    )
    _configure_common(conn)
    if check_version:
        verify_schema_version(conn)
    return conn


def connect_ro(db_path: Path, *, check_version: bool = True) -> sqlite3.Connection:
    """Open a DB-enforced read-only SQLite connection (?mode=ro + PRAGMA query_only=ON)."""
    encoded = quote(str(db_path.resolve()), safe="/")
    uri = f"file:{encoded}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5.0)
    _configure_common(conn)
    conn.execute("PRAGMA query_only = ON")
    if check_version:
        verify_schema_version(conn)
    return conn


@contextmanager
def write_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Execute a single atomic write transaction using BEGIN IMMEDIATE."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
