"""Checked SQLite backups shared by scheduled backups, migrations and restore."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path


class BackupError(RuntimeError):
    """Raised when a backup copy cannot be written or fails its integrity check."""


def integrity_problems(conn: sqlite3.Connection, *, limit: int = 5) -> list[str]:
    """Return `PRAGMA integrity_check` messages, or an empty list when the database is ok."""
    rows = [str(r[0]) for r in conn.execute(f"PRAGMA integrity_check({int(limit)})").fetchall()]
    return [] if rows == ["ok"] else rows


def fsync_dir(path: Path) -> None:
    """Flush a directory entry change (rename/unlink) to disk where the platform allows it."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_checked_backup(src: sqlite3.Connection, dest: Path) -> int:
    """Copy `src` to `dest` with the online backup API, verify it, then move it into place.

    The copy is written to a hidden temporary file next to `dest`, checked with
    `PRAGMA integrity_check`, flushed to disk and only then renamed to `dest`, so `dest` is either
    absent or a complete, checked database. Returns the copy's `PRAGMA user_version`.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")
    for leftover in (tmp, tmp.with_name(tmp.name + "-wal"), tmp.with_name(tmp.name + "-shm")):
        leftover.unlink(missing_ok=True)

    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
            problems = integrity_problems(dst)
            if problems:
                raise BackupError(f"Backup integrity_check failed: {'; '.join(problems)}")
            version = int(dst.execute("PRAGMA user_version").fetchone()[0])
        finally:
            dst.close()
        with tmp.open("rb+") as fh:
            os.fsync(fh.fileno())
        tmp.replace(dest)
        fsync_dir(dest.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return version
