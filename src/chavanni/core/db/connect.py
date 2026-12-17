"""SQLite WAL connection helpers for Chavanni."""

from __future__ import annotations

import fcntl
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

SCHEMA_VERSION = 5
_SIDECARS = ("-wal", "-shm", "-journal")
_LOCK_FILENAME = "database.lock"


class SchemaVersionError(RuntimeError):
    """Raised when the database user_version does not match code expectations."""


class DatabaseNeedsRecoveryError(RuntimeError):
    """Raised when a rollback journal needs a read-write connection to recover the database."""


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


def _sidecar(db_path: Path, suffix: str) -> Path:
    return db_path.with_name(db_path.name + suffix)


def _sidecar_exists(db_path: Path, suffix: str) -> bool:
    try:
        return os.path.lexists(_sidecar(db_path, suffix))
    except OSError:
        return True


def has_sidecars(db_path: Path) -> bool:
    """Whether a `-wal`, `-shm` or `-journal` file exists beside the database."""
    return any(_sidecar_exists(db_path, suffix) for suffix in _SIDECARS)


def _database_lock_held(db_path: Path) -> bool:
    """Probe an existing `locks/database.lock` without creating or modifying it.

    A held lock means a Chavanni service or command may be live (and `restore` may be swapping
    the database), so immutable reads must not be used. If the file does not exist it cannot be
    held; if it cannot be opened or probed, assume it may be held.
    """
    lock_path = db_path.parent / "locks" / _LOCK_FILENAME
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)


def _can_use_immutable(db_path: Path) -> bool:
    """`immutable=1` is safe only when no sidecar exists and no CLI lock is held."""
    return not has_sidecars(db_path) and not _database_lock_held(db_path)


def _uri_for(db_path: Path, *, immutable: bool) -> str:
    encoded = quote(str(db_path.resolve()), safe="/")
    if immutable:
        return f"file:{encoded}?mode=ro&immutable=1"
    return f"file:{encoded}?mode=ro"


def read_only_uri(db_path: Path, *, immutable_if_clean: bool = False) -> str:
    """SQLite URI for a read-only connection.

    SQLite's `immutable=1` disables file locking and ignores WAL/rollback sidecars, so it is only
    safe when no `-wal`, `-shm` or `-journal` exists and an existing `locks/database.lock` is not
    held by another process. Otherwise plain `?mode=ro` is required so SQLite sees live writers,
    pending WAL frames, hot journals and restore locking. Callers that make one-shot reads should
    use `run_read_only`, which also verifies the file afterwards and retries in plain mode.
    """
    return _uri_for(db_path, immutable=immutable_if_clean and _can_use_immutable(db_path))


def connect_ro(
    db_path: Path, *, check_version: bool = True, immutable_if_clean: bool = False
) -> sqlite3.Connection:
    """Open a DB-enforced read-only SQLite connection (?mode=ro + PRAGMA query_only=ON).

    Always uses SQLite locking (`?mode=ro`): a long-lived connection cannot verify the file after
    each read, so `immutable=1` is only used by the verified one-shot `run_read_only` helper.
    `immutable_if_clean` is kept for callers of the older API and does not weaken this connection.
    """
    del immutable_if_clean
    conn = sqlite3.connect(
        _uri_for(db_path, immutable=False), uri=True, isolation_level=None, timeout=5.0
    )
    _configure_common(conn)
    conn.execute("PRAGMA query_only = ON")
    if check_version:
        verify_schema_version(conn)
    return conn


def _file_key(db_path: Path) -> tuple[int, int, int] | None:
    """Identity of the database file, to notice any write (or replacement) during a read."""
    try:
        st = db_path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _execute_read[T](
    db_path: Path,
    operation: Callable[[sqlite3.Connection], T],
    *,
    immutable: bool,
    check_version: bool,
) -> T:
    conn = sqlite3.connect(
        _uri_for(db_path, immutable=immutable),
        uri=True,
        isolation_level=None,
        timeout=5.0,
    )
    try:
        _configure_common(conn)
        conn.execute("PRAGMA query_only = ON")
        if check_version:
            verify_schema_version(conn)
        return operation(conn)
    finally:
        conn.close()


def run_read_only[T](
    db_path: Path,
    operation: Callable[[sqlite3.Connection], T],
    *,
    check_version: bool = True,
    allow_immutable: bool = True,
) -> T:
    """Run a one-shot read, using `immutable=1` only when safe and verifying it afterwards.

    If the database file changes or a sidecar appears during an immutable read, or SQLite raises
    any `DatabaseError`, the result is discarded and the operation is redone once with plain
    `?mode=ro` (which uses SQLite's own locking). With a `-journal` present, plain read-only cannot
    roll a hot journal back, so that failure is reported as `DatabaseNeedsRecoveryError` instead
    of returning torn or partially recovered data.
    """
    if allow_immutable and _can_use_immutable(db_path):
        before = _file_key(db_path)
        try:
            result = _execute_read(
                db_path, operation, immutable=True, check_version=check_version
            )
        except sqlite3.DatabaseError:
            pass  # Discard any partial result and retry with SQLite locking.
        else:
            if (
                before is not None
                and _file_key(db_path) == before
                and not has_sidecars(db_path)
            ):
                return result
            # The file changed or a sidecar appeared mid-read: discard and retry plain.

    try:
        return _execute_read(db_path, operation, immutable=False, check_version=check_version)
    except sqlite3.DatabaseError as exc:
        if _sidecar_exists(db_path, "-journal"):
            raise DatabaseNeedsRecoveryError(
                f"Could not read {db_path}: the database needs recovery; start the app or run "
                "`chavanni migrate`. Nothing was changed."
            ) from exc
        raise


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
