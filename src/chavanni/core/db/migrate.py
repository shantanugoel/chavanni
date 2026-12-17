"""Schema migration runner using PRAGMA user_version.

Safety rules:

- Before an existing database is upgraded, a checked copy is written to
  `backups/pre-migration/chavanni-v<old>-to-v<new>-<IST timestamp>.db`. A brand-new database
  (no tables, `user_version` 0) is not backed up.
- Each numbered migration runs inside one `BEGIN IMMEDIATE` transaction together with its
  `PRAGMA user_version` bump. If any statement fails, the whole migration is rolled back and the
  database stays at the previous version, unchanged and usable.
- Migration files therefore must not contain transaction control (`BEGIN`, `COMMIT`, `END`,
  `ROLLBACK`, `SAVEPOINT`, `RELEASE`) or statements SQLite refuses inside a transaction
  (`VACUUM`, `PRAGMA journal_mode`). Those are rejected before anything runs.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from chavanni.core.clock import now_ist
from chavanni.core.db.backup import write_checked_backup
from chavanni.core.db.connect import SCHEMA_VERSION

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
PRE_MIGRATION_DIRNAME = "pre-migration"

_FORBIDDEN_KEYWORDS = {"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "VACUUM"}
_LEADING_COMMENTS = re.compile(r"\A(?:\s+|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*", re.DOTALL)
_JOURNAL_MODE = re.compile(r"\APRAGMA\s+(?:\w+\s*\.\s*)?journal_mode\b", re.IGNORECASE)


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


def _pre_migration_backup(conn: sqlite3.Connection, backups_dir: Path, old: int, new: int) -> Path | None:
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
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        # journal_mode cannot change inside a transaction, so it is set before any migration.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])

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
            backup_path = _pre_migration_backup(conn, backups_root, current, pending[-1][0])

        for version, sql_file, statements in planned:
            try:
                _apply_one(conn, version, sql_file, statements)
            except sqlite3.Error as exc:
                at = int(conn.execute("PRAGMA user_version").fetchone()[0])
                where = f" A backup taken before migrating is at {backup_path}." if backup_path else ""
                raise MigrationError(
                    f"Migration {sql_file.name} failed and was rolled back: {exc}. "
                    f"The database is unchanged by it and still at schema version {at}.{where}"
                ) from exc

        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != SCHEMA_VERSION:
            raise MigrationError(f"Expected schema version {SCHEMA_VERSION}, got {current}")
        return current
    finally:
        conn.close()
