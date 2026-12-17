"""SQLite WAL connection helpers for Chavanni."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

SCHEMA_VERSION = 5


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


def _has_pending_wal(db_path: Path) -> bool:
    wal = db_path.with_name(db_path.name + "-wal")
    try:
        return wal.is_file() and wal.stat().st_size > 0
    except OSError:
        return True


def read_only_uri(db_path: Path, *, immutable_if_clean: bool = False) -> str:
    """SQLite URI for a read-only connection.

    With a non-empty `-wal` beside the database, a live process may hold uncheckpointed data, so
    plain `?mode=ro` is needed to read it. Otherwise SQLite can open a WAL database read-only
    without creating `-shm`/`-wal` sidecars (which also fails in a read-only folder) by using
    `immutable=1`. Only one-shot readers that do not need to see later writes should opt in.
    """
    encoded = quote(str(db_path.resolve()), safe="/")
    if immutable_if_clean and not _has_pending_wal(db_path):
        return f"file:{encoded}?mode=ro&immutable=1"
    return f"file:{encoded}?mode=ro"


def connect_ro(
    db_path: Path, *, check_version: bool = True, immutable_if_clean: bool = False
) -> sqlite3.Connection:
    """Open a DB-enforced read-only SQLite connection (?mode=ro + PRAGMA query_only=ON)."""
    uri = read_only_uri(db_path, immutable_if_clean=immutable_if_clean)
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
