"""Restore the database from a backup file, and the lock that keeps it from happening under the app.

"In use" detection
------------------
Every `chavanni` command that opens the database (`web`, `scheduler`, `mcp`, `run`, `import`,
`migrate`, `seed-demo`, `secret`, `auth`, `mcp-token`) holds a *shared* `flock` on
`locks/database.lock` for as long as it runs. `chavanni restore` takes the same lock *exclusively*
and without waiting, so it refuses to run while any of those processes is alive, and they refuse to
start while a restore is running. This covers processes started through the `chavanni` CLI on the
same machine (including Docker containers sharing the data volume). It does not cover other
programs that open the file directly (the `sqlite3` shell, a Python session, a server started
without the CLI) or file systems where `flock` is not shared between hosts (for example some NFS
setups). Even then the swap below goes through SQLite's own locking, so such a reader sees either
the old or the new database, never a mix.

Restore steps
-------------
1. Copy the backup (and any `-wal`/`-journal` file next to it) into a private staging folder, so
   the user's file is never modified and what is checked is exactly what is installed.
2. Refuse unless the copy opens, passes `PRAGMA integrity_check`, is a Chavanni database and its
   `user_version` is not newer than this code. An older schema is upgraded on the staging copy
   (with the normal migrations) before anything else happens, so the live database is never left
   at an old version and a failed upgrade changes nothing.
3. Save the current database to `backups/pre-restore/` as a checked backup. If it is too damaged
   to back up that way, its files (`chavanni.db`, `-wal`, `-shm`) are copied as found into a
   `...-unverified/` folder instead.
4. Write the staged copy into the live path with SQLite's online backup API, which replaces the
   whole database in one transaction and keeps the live `-wal`/`-shm` consistent, then checkpoint
   and truncate the WAL. If the live file cannot be opened as a database at all, it is replaced by
   renaming the (fsynced) staged file over it after deleting the old `-wal`/`-shm`.
5. Re-open the result with the normal schema check and run `PRAGMA integrity_check` again.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from chavanni.core.clock import now_ist
from chavanni.core.config import Config
from chavanni.core.db.backup import BackupError, fsync_dir, integrity_problems, write_checked_backup
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw
from chavanni.core.db.migrate import MigrationError, migrate

LOCK_FILENAME = "database.lock"
PRE_RESTORE_DIRNAME = "pre-restore"
REQUIRED_TABLES = frozenset({"pans", "accounts", "instruments", "ledger_events"})
_SIDECARS = ("-wal", "-shm", "-journal")
_NOTHING_CHANGED = "Nothing was changed."


class RestoreError(RuntimeError):
    """The backup file was refused or could not be restored."""


class DatabaseInUseError(RuntimeError):
    """Another Chavanni process holds the database lock."""


@dataclass(frozen=True, slots=True)
class RestoreResult:
    source: Path
    source_version: int
    restored_version: int
    # Where the database that was replaced was saved (None if there was none).
    saved_current: Path | None
    saved_current_verified: bool


@contextmanager
def database_access_lock(config: Config, *, exclusive: bool = False) -> Iterator[None]:
    """Hold the data directory's database lock: shared for app processes, exclusive for restore."""
    config.locks_dir.mkdir(parents=True, exist_ok=True)
    fh = (config.locks_dir / LOCK_FILENAME).open("a")
    try:
        try:
            fcntl.flock(fh.fileno(), (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            if exclusive:
                raise DatabaseInUseError(
                    "The database is in use by another Chavanni process (web server, scheduler, MCP "
                    "server, or a running command such as `run`, `import` or `migrate`). Stop them, "
                    f"then run the restore again. {_NOTHING_CHANGED}"
                ) from exc
            raise DatabaseInUseError(
                "A `chavanni restore` is replacing the database right now. Wait for it to finish, "
                "then try again."
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def _sidecar(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _stamp() -> str:
    return now_ist().strftime("%Y%m%dT%H%M%S")


def _unique(path: Path) -> Path:
    candidate, n = path, 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
    return candidate


def _stage(source: Path, staging_dir: Path) -> Path:
    staged = staging_dir / "staged.db"
    shutil.copyfile(source, staged)
    # A copy of a database that was open may keep recent changes (or an unfinished transaction to
    # roll back) in its -wal / -journal file; SQLite applies it when the staged copy is opened.
    for suffix in ("-wal", "-journal"):
        side = _sidecar(source, suffix)
        if side.is_file():
            shutil.copyfile(side, _sidecar(staged, suffix))
    return staged


def _inspect(staged: Path, source: Path) -> int:
    """Return the staged copy's schema version, or raise RestoreError explaining why it is refused."""
    try:
        conn = sqlite3.connect(str(staged))
        try:
            problems = integrity_problems(conn)
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_NOTADB:
            raise RestoreError(
                f"{source} is not a readable SQLite database ({exc}). {_NOTHING_CHANGED}"
            ) from exc
        raise RestoreError(
            f"{source} failed the SQLite integrity check ({exc}). The file is damaged; choose another "
            f"backup. {_NOTHING_CHANGED}"
        ) from exc

    if problems:
        raise RestoreError(
            f"{source} failed the SQLite integrity check: {'; '.join(problems)}. The file is damaged; "
            f"choose another backup. {_NOTHING_CHANGED}"
        )
    if version > SCHEMA_VERSION:
        raise RestoreError(
            f"{source} has schema version {version}, which was written by a newer version of Chavanni "
            f"than this one (schema version {SCHEMA_VERSION}). Upgrade Chavanni first, then restore. "
            f"{_NOTHING_CHANGED}"
        )
    if version < 1 or not REQUIRED_TABLES <= tables:
        raise RestoreError(
            f"{source} is not a Chavanni database (schema version {version}, missing tables: "
            f"{', '.join(sorted(REQUIRED_TABLES - tables)) or 'none'}). {_NOTHING_CHANGED}"
        )
    return version


def _save_current(config: Config) -> tuple[Path | None, bool]:
    live = config.db_path
    if not live.exists():
        return None, False
    pre_dir = config.backups_dir / PRE_RESTORE_DIRNAME
    stamp = _stamp()
    dest = _unique(pre_dir / f"chavanni-pre-restore-{stamp}.db")
    try:
        conn = sqlite3.connect(str(live), timeout=5.0)
        try:
            write_checked_backup(conn, dest)
        finally:
            conn.close()
        return dest, True
    except (sqlite3.DatabaseError, BackupError):
        # Too damaged for a checked copy: keep the files exactly as found instead.
        raw_dir = _unique(pre_dir / f"chavanni-pre-restore-{stamp}-unverified")
        raw_dir.mkdir(parents=True)
        for suffix in ("", *_SIDECARS):
            src = _sidecar(live, suffix)
            if src.is_file():
                shutil.copy2(src, raw_dir / src.name)
        fsync_dir(raw_dir)
        return raw_dir, False


def _replace_file(staged: Path, live: Path) -> None:
    """Swap the staged file into place when the live file is not a usable SQLite database."""
    conn = sqlite3.connect(str(staged))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in _SIDECARS:
        _sidecar(staged, suffix).unlink(missing_ok=True)
    with staged.open("rb+") as fh:
        os.fsync(fh.fileno())
    # Old -wal frames would be replayed onto the new file, so they must go before the rename.
    for suffix in _SIDECARS:
        _sidecar(live, suffix).unlink(missing_ok=True)
    os.replace(staged, live)
    fsync_dir(live.parent)


def _install(staged: Path, live: Path, *, live_damaged: bool) -> None:
    src = sqlite3.connect(str(staged))
    try:
        dst = sqlite3.connect(str(live), timeout=5.0)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = WAL")
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return
        finally:
            dst.close()
    except sqlite3.DatabaseError as exc:
        if not live_damaged:
            raise RestoreError(
                f"Could not write the backup into {live} ({exc}). Is another program using the "
                f"database? {_NOTHING_CHANGED}"
            ) from exc
    finally:
        src.close()
    _replace_file(staged, live)


def restore_database(config: Config, source: Path) -> RestoreResult:
    """Replace the live database with `source` after checking it. See the module docstring."""
    source = source.expanduser()
    if not source.is_file():
        raise RestoreError(f"Backup file not found: {source}. {_NOTHING_CHANGED}")
    live = config.db_path
    if live.exists() and source.resolve() == live.resolve():
        raise RestoreError(f"{source} is the live database itself; choose a backup file. {_NOTHING_CHANGED}")

    config.ensure_dirs()
    with database_access_lock(config, exclusive=True):
        with tempfile.TemporaryDirectory(dir=config.data_dir, prefix=".restore-") as tmp:
            staged = _stage(source, Path(tmp))
            source_version = _inspect(staged, source)
            if source_version < SCHEMA_VERSION:
                try:
                    migrate(staged, backup=False)
                except MigrationError as exc:
                    raise RestoreError(
                        f"{source} has schema version {source_version} and could not be upgraded to "
                        f"{SCHEMA_VERSION}: {exc} {_NOTHING_CHANGED}"
                    ) from exc

            saved, verified = _save_current(config)
            _install(staged, live, live_damaged=saved is not None and not verified)

        conn = connect_rw(live)
        try:
            problems = integrity_problems(conn)
            restored_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
        if problems:
            raise RestoreError(
                f"The restored database failed its integrity check: {'; '.join(problems)}. "
                f"The database as it was before the restore is saved at {saved}."
            )

    return RestoreResult(
        source=source,
        source_version=source_version,
        restored_version=restored_version,
        saved_current=saved,
        saved_current_verified=verified,
    )
