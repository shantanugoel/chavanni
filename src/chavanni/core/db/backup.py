"""Checked SQLite backups shared by scheduled backups, migrations and restore."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path

from chavanni.core.db.connect import read_schema_version
from chavanni.core.permissions import ensure_private_dir, private_database_files
from chavanni.core.permissions import fsync_dir as fsync_dir

# How long a backup waits for another connection's lock before giving up. Python's
# Connection.backup() would otherwise retry forever while the database stays locked.
BACKUP_BUSY_TIMEOUT_SECONDS = 30.0
# What `write_checked_backup` and `create_full_backup_file` call a copy that isn't finished.
_PARTIAL_COPY_RE = re.compile(r"^\.chavanni-.+\.(db|chavanni-backup)\..+\.tmp(-wal|-shm|-journal)?$")
_PARTIAL_COPY_MAX_AGE_SECONDS = 24 * 60 * 60


class BackupError(RuntimeError):
    """Raised when a backup copy cannot be written or fails its integrity check."""


class BackupBusyError(BackupError):
    """Raised when the source or destination stayed locked for longer than the timeout."""


def integrity_problems(conn: sqlite3.Connection, *, limit: int = 5) -> list[str]:
    """Return `PRAGMA integrity_check` messages, or an empty list when the database is ok."""
    rows = [str(r[0]) for r in conn.execute(f"PRAGMA integrity_check({int(limit)})").fetchall()]
    return [] if rows == ["ok"] else rows


def run_backup(
    src: sqlite3.Connection, dst: sqlite3.Connection, *, busy_timeout: float | None = None
) -> None:
    """`src.backup(dst)` in one step, but give up if a lock keeps it busy for `busy_timeout` seconds."""
    limit = BACKUP_BUSY_TIMEOUT_SECONDS if busy_timeout is None else busy_timeout
    busy_since: list[float] = []

    def _progress(status: int, _remaining: int, _total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if not busy_since:
                busy_since.append(time.monotonic())
            elif time.monotonic() - busy_since[0] > limit:
                raise BackupBusyError(
                    f"The database stayed locked by another connection for more than {limit:g}s."
                )
        else:
            busy_since.clear()

    src.backup(dst, progress=_progress)


def write_checked_backup(src: sqlite3.Connection, dest: Path, *, busy_timeout: float | None = None) -> int:
    """Copy `src` to `dest` with the online backup API, verify it, then move it into place.

    The copy is written to a uniquely named hidden temporary file next to `dest` (so concurrent
    writers never share one), checked with `PRAGMA integrity_check`, flushed to disk and only then
    renamed to `dest`, so `dest` is either absent or a complete, checked database. Returns the
    copy's `PRAGMA user_version`.
    """
    ensure_private_dir(dest.parent)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            run_backup(src, dst, busy_timeout=busy_timeout)
            problems = integrity_problems(dst)
            if problems:
                raise BackupError(f"Backup integrity_check failed: {'; '.join(problems)}")
            version = read_schema_version(dst)
        finally:
            dst.close()
        with tmp.open("rb+") as fh:
            os.fsync(fh.fileno())
        private_database_files(tmp)  # mkstemp makes the file 0600; keep any sidecar the same
        tmp.replace(dest)
        fsync_dir(dest.parent)
    except BaseException:
        for leftover in (tmp, tmp.with_name(tmp.name + "-wal"), tmp.with_name(tmp.name + "-shm")):
            leftover.unlink(missing_ok=True)
        raise
    return version


def remove_old_partial_copies(directory: Path) -> None:
    """Remove unfinished copies, readable or encrypted, left by a backup that was killed."""
    if directory.is_symlink():
        return
    limit = time.time() - _PARTIAL_COPY_MAX_AGE_SECONDS  # a newer one may still be being written
    try:
        paths = list(directory.iterdir())
    except OSError:
        return
    for path in paths:
        try:
            if (
                _PARTIAL_COPY_RE.match(path.name)
                and path.is_file()
                and not path.is_symlink()
                and path.stat().st_mtime < limit
            ):
                path.unlink()
        except OSError:
            continue
