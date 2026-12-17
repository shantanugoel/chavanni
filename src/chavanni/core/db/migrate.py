"""Schema migration runner using PRAGMA user_version.

Safety rules:

- Before an existing database is upgraded, a checked copy is written to
  `backups/pre-migration/chavanni-v<old>-to-v<new>-<IST timestamp>.db`. A brand-new database
  (no tables, `user_version` 0) is not backed up. A SHA-256 fingerprint of the database files is
  stored next to the copy (`.db.fingerprint`); when a later attempt finds the database unchanged
  since that copy (for example a service restart loop around a failing migration) it reuses the
  copy instead of writing another one. The fingerprint file is removed once the upgrade succeeds.
- Each numbered migration runs inside one `BEGIN IMMEDIATE` transaction together with its
  `PRAGMA user_version` bump. If any statement fails, the whole migration is rolled back and the
  database stays at the previous version, unchanged and usable.
- Foreign keys are switched off on the migration connection (outside the transaction, which is the
  only place SQLite honours it), so SQLite's documented table-rebuild procedure works. Before each
  COMMIT the runner runs `PRAGMA foreign_key_check`; any violation rolls the migration back.
- Migration files therefore must not contain transaction control (`BEGIN`, `COMMIT`, `END`,
  `ROLLBACK`, `SAVEPOINT`, `RELEASE`), statements SQLite refuses inside a transaction
  (`VACUUM`, `PRAGMA journal_mode`) or `PRAGMA foreign_keys` (the runner handles it). Those are
  rejected before anything runs.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

from chavanni.core.clock import now_ist
from chavanni.core.db.backup import BackupError, write_checked_backup
from chavanni.core.db.connect import SCHEMA_VERSION

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
PRE_MIGRATION_DIRNAME = "pre-migration"

_FORBIDDEN_KEYWORDS = {"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "VACUUM"}
_LEADING_COMMENTS = re.compile(r"\A(?:\s+|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*", re.DOTALL)
_JOURNAL_MODE = re.compile(r"\APRAGMA\s+(?:\w+\s*\.\s*)?journal_mode\b", re.IGNORECASE)
_FOREIGN_KEYS = re.compile(r"\APRAGMA\s+(?:\w+\s*\.\s*)?foreign_keys\b", re.IGNORECASE)
FINGERPRINT_SUFFIX = ".fingerprint"


class MigrationError(RuntimeError):
    """Raised when migrations cannot be applied. The database is left at a known version."""


def split_statements(script: str) -> list[str]:
    """Split a SQL script into complete statements (trigger bodies and quoted `;` stay intact)."""
    statements: list[str] = []
    current = ""
    for part in script.split(";"):
        current += part + ";"
        if sqlite3.complete_statement(current):
            statements.append(current)
            current = ""
    # The final `+ ";"` was synthetic: drop a trailing fragment that is only whitespace/comments.
    if current.strip(" \t\r\n;") and _LEADING_COMMENTS.sub("", current[:-1]).strip():
        statements.append(current[:-1])
    return [s for s in statements if _LEADING_COMMENTS.sub("", s).strip(" \t\r\n;")]


def check_statement_allowed(statement: str, filename: str) -> None:
    """Reject statements that would break the one-transaction-per-migration guarantee."""
    body = _LEADING_COMMENTS.sub("", statement).lstrip()
    first = re.match(r"[A-Za-z]+", body)
    keyword = first.group(0).upper() if first else ""
    if keyword in _FORBIDDEN_KEYWORDS or _JOURNAL_MODE.match(body):
        shown = " ".join(body.split())[:60]
        raise MigrationError(
            f"Migration {filename} contains `{shown}`. Migrations run inside one transaction, so they "
            "must not use BEGIN/COMMIT/END/ROLLBACK/SAVEPOINT/RELEASE, VACUUM or PRAGMA journal_mode. "
            "Nothing was applied."
        )
    if _FOREIGN_KEYS.match(body):
        raise MigrationError(
            f"Migration {filename} contains `PRAGMA foreign_keys`. SQLite ignores it inside a "
            "transaction; the migration runner already turns foreign keys off for every migration and "
            "runs PRAGMA foreign_key_check before committing. Remove the line. Nothing was applied."
        )


class ForeignKeyCheckError(MigrationError):
    """A migration left rows that break a foreign key; it was rolled back."""


def _pending(current: int, migrations_dir: Path) -> list[tuple[int, Path]]:
    found: list[tuple[int, Path]] = []
    for sql_file in sorted(migrations_dir.glob("*.sql")):
        version = int(sql_file.name.split("_", 1)[0])
        if version > current:
            found.append((version, sql_file))
    return sorted(found)


def _is_new_database(conn: sqlite3.Connection, current: int) -> bool:
    if current != 0:
        return False
    return conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0


def _fingerprint(conn: sqlite3.Connection, db_path: Path) -> str:
    """SHA-256 of the database file (after folding the WAL in) plus any WAL left over."""
    # A full checkpoint makes the main file hold everything; if a reader prevents it, the remaining
    # WAL bytes are hashed too, so the fingerprint can only become stricter, never looser.
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    h = hashlib.sha256()
    for path in (db_path, db_path.with_name(db_path.name + "-wal")):
        if not path.is_file() or path.stat().st_size == 0:
            continue
        h.update(path.name.encode() + b"\0")
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def _fingerprint_file(backup: Path) -> Path:
    return backup.with_name(backup.name + FINGERPRINT_SUFFIX)


def _reusable_backup(backups_dir: Path, old: int, new: int, fingerprint: str) -> Path | None:
    """An earlier checked `v<old>-to-v<new>` copy taken when the database looked exactly like now."""
    for candidate in sorted((backups_dir / PRE_MIGRATION_DIRNAME).glob(f"chavanni-v{old}-to-v{new}-*.db")):
        marker = _fingerprint_file(candidate)
        try:
            if candidate.is_file() and marker.read_text(encoding="utf-8").strip() == fingerprint:
                return candidate
        except OSError:
            continue
    return None


def _pre_migration_backup(
    conn: sqlite3.Connection, db_path: Path, backups_dir: Path, old: int, new: int
) -> Path | None:
    fingerprint = _fingerprint(conn, db_path)
    reused = _reusable_backup(backups_dir, old, new, fingerprint)
    if reused is not None:
        return reused
    stamp = now_ist().strftime("%Y%m%dT%H%M%S")
    dest = backups_dir / PRE_MIGRATION_DIRNAME / f"chavanni-v{old}-to-v{new}-{stamp}.db"
    n = 1
    while dest.exists():
        n += 1
        dest = dest.with_name(f"chavanni-v{old}-to-v{new}-{stamp}-{n}.db")
    copied_version = write_checked_backup(conn, dest)
    if copied_version != old:
        # Another `chavanni` process started migrating meanwhile and took its own backup first; this
        # copy is already past `old`, so drop it. The per-migration version re-check skips its work.
        dest.unlink(missing_ok=True)
        return None
    marker = _fingerprint_file(dest)
    tmp_marker = marker.with_name(f".{marker.name}.tmp")
    tmp_marker.write_text(fingerprint + "\n", encoding="utf-8")
    tmp_marker.replace(marker)
    return dest


def _apply_one(conn: sqlite3.Connection, version: int, sql_file: Path, statements: list[str]) -> bool:
    """Apply one migration atomically. Returns False if another process already applied it."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Re-read under the write lock: a concurrent `chavanni` start may have migrated already.
        if int(conn.execute("PRAGMA user_version").fetchone()[0]) >= version:
            conn.execute("ROLLBACK")
            return False
        for stmt in statements:
            conn.execute(stmt)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            shown = "; ".join(f"{r[0]} row {r[1]} -> {r[2]}" for r in violations[:5])
            raise ForeignKeyCheckError(f"it leaves rows that break foreign keys ({shown})")
        conn.execute(f"PRAGMA user_version = {int(version)}")
        conn.execute("COMMIT")
        return True
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def migrate(db_path: Path, *, backups_dir: Path | None = None, backup: bool = True) -> int:
    """Ensure WAL mode and apply pending numbered SQL migrations, each in its own transaction.

    `backups_dir` defaults to `<db dir>/backups` (the same place as `Config.backups_dir`).
    `backup=False` skips the pre-migration copy; only for throwaway copies (restore staging).
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    backups_root = backups_dir if backups_dir is not None else db_path.parent / "backups"
    # autocommit=True: the sqlite3 module never opens or commits transactions on its own, so the
    # explicit BEGIN/COMMIT below are the only transaction boundaries.
    conn = sqlite3.connect(str(db_path), autocommit=True, timeout=5.0)
    try:
        # Off for the whole run (it cannot change inside a transaction); each migration is checked
        # with PRAGMA foreign_key_check before it commits, and it is switched back on at the end.
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA busy_timeout = 5000")
        # journal_mode cannot change inside a transaction, so it is set before any migration.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        start = current

        pending = _pending(current, MIGRATIONS_DIR)
        known = max([SCHEMA_VERSION, *(v for v, _ in pending)])
        if current > known:
            raise MigrationError(
                f"Database schema version {current} is newer than this version of Chavanni supports "
                f"({SCHEMA_VERSION}). Upgrade Chavanni, or restore a backup made by this version."
            )
        if not pending:
            if current != SCHEMA_VERSION:
                raise MigrationError(f"Expected schema version {SCHEMA_VERSION}, got {current}")
            return current

        # Parse and vet every pending file before touching the database.
        planned: list[tuple[int, Path, list[str]]] = []
        for version, sql_file in pending:
            statements = split_statements(sql_file.read_text(encoding="utf-8"))
            for stmt in statements:
                check_statement_allowed(stmt, sql_file.name)
            planned.append((version, sql_file, statements))

        backup_path: Path | None = None
        if backup and not _is_new_database(conn, current):
            try:
                backup_path = _pre_migration_backup(conn, db_path, backups_root, current, pending[-1][0])
            except (OSError, sqlite3.Error, BackupError) as exc:
                raise MigrationError(
                    f"Could not write the pre-migration backup to {backups_root / PRE_MIGRATION_DIRNAME} "
                    f"({exc}). Nothing was applied; the database is still at schema version {current}."
                ) from exc

        for version, sql_file, statements in planned:
            try:
                _apply_one(conn, version, sql_file, statements)
            except (sqlite3.Error, ForeignKeyCheckError) as exc:
                at = int(conn.execute("PRAGMA user_version").fetchone()[0])
                where = f" A backup taken before migrating is at {backup_path}." if backup_path else ""
                raise MigrationError(
                    f"Migration {sql_file.name} failed and was rolled back: {exc}. "
                    f"The database is unchanged by it and still at schema version {at}.{where}"
                ) from exc

        conn.execute("PRAGMA foreign_keys = ON")
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if backup_path is not None:
            # The database has moved past `start`, so no `v<start>-to-...` copy can be reused again.
            for marker in backup_path.parent.glob(f"chavanni-v{start}-to-v*.db{FINGERPRINT_SUFFIX}"):
                marker.unlink(missing_ok=True)
        if current != SCHEMA_VERSION:
            raise MigrationError(f"Expected schema version {SCHEMA_VERSION}, got {current}")
        return current
    finally:
        conn.close()
