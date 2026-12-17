"""Migrations: a checked backup before upgrading, and each migration applied atomically."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from chavanni.core.db import migrate as migrate_mod
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw, write_tx
from chavanni.core.db.migrate import MIGRATIONS_DIR, migrate

BROKEN_MIGRATION = """
-- A migration that does real work and then fails part-way through.
CREATE TABLE half_applied (id INTEGER PRIMARY KEY) STRICT;
INSERT INTO app_settings (key, value, updated_at) VALUES ('half_applied', 'yes', '2026-01-01');
UPDATE app_settings SET value = 'changed' WHERE key = 'mcp_http_enabled';
ALTER TABLE pans ADD COLUMN half_applied TEXT;
CREATE TRIGGER half_applied_trg AFTER INSERT ON pans BEGIN
    INSERT INTO half_applied (id) VALUES (NULL);
END;
INSERT INTO no_such_table_in_this_migration (x) VALUES (1);
"""


def _snapshot(db_path: Path) -> tuple[int, list[str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        return version, list(conn.iterdump())
    finally:
        conn.close()


def _migrations_with(tmp_path: Path, extra: dict[str, str]) -> Path:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    for f in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(f, mig_dir / f.name)
    for name, body in extra.items():
        (mig_dir / name).write_text(body, encoding="utf-8")
    return mig_dir


def _seed_some_rows(db_path: Path) -> None:
    conn = connect_rw(db_path)
    try:
        with write_tx(conn):
            conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) "
                "VALUES ('ABCDE1234F', 'Test Person', 1, '2026-01-01')"
            )
    finally:
        conn.close()


def _make_v1_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect_rw(db_path, check_version=False)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript((MIGRATIONS_DIR / "001_initial.sql").read_text(encoding="utf-8"))
    conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Old', 1, '2026-01-01')"
    )
    conn.close()


def test_failing_migration_leaves_database_unchanged_and_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    _seed_some_rows(db_path)
    before = _snapshot(db_path)
    assert before[0] == SCHEMA_VERSION

    broken_version = SCHEMA_VERSION + 1
    mig_dir = _migrations_with(tmp_path, {f"{broken_version:03d}_broken.sql": BROKEN_MIGRATION})
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", mig_dir)

    with pytest.raises(Exception, match="no_such_table_in_this_migration"):
        migrate(db_path)

    # Nothing from the failed migration survived, not even its first statements.
    assert _snapshot(db_path) == before

    # The database is still usable by the current code.
    conn = connect_rw(db_path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        with write_tx(conn):
            conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) "
                "VALUES ('PQRST6789K', 'Another', 0, '2026-01-02')"
            )
        assert conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 2
    finally:
        conn.close()


def test_failed_migration_reports_version_and_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    _seed_some_rows(db_path)
    broken_version = SCHEMA_VERSION + 1
    mig_dir = _migrations_with(tmp_path, {f"{broken_version:03d}_broken.sql": BROKEN_MIGRATION})
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", mig_dir)

    with pytest.raises(migrate_mod.MigrationError) as excinfo:
        migrate(db_path)
    msg = str(excinfo.value)
    assert f"{broken_version:03d}_broken.sql" in msg
    assert f"schema version {SCHEMA_VERSION}" in msg

    backups = list((db_path.parent / "backups" / "pre-migration").glob("*.db"))
    assert len(backups) == 1
    assert backups[0].name.startswith(f"chavanni-v{SCHEMA_VERSION}-to-v{broken_version}-")
    assert str(backups[0]) in msg


def test_migration_with_transaction_control_is_refused_before_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    before = _snapshot(db_path)
    v = SCHEMA_VERSION + 1
    script = (
        "CREATE TABLE early (id INTEGER PRIMARY KEY);\n"
        "COMMIT;\n"
        "CREATE TABLE late (id INTEGER PRIMARY KEY);\n"
    )
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", _migrations_with(tmp_path, {f"{v:03d}_tx.sql": script}))

    with pytest.raises(migrate_mod.MigrationError, match="COMMIT"):
        migrate(db_path)
    assert _snapshot(db_path) == before


def test_successful_multi_step_upgrade_applies_each_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    _make_v1_db(db_path)
    v3 = SCHEMA_VERSION + 1
    good = (
        "CREATE TABLE step_three (id INTEGER PRIMARY KEY, note TEXT) STRICT;\n"
        "CREATE TRIGGER step_three_trg AFTER INSERT ON step_three BEGIN\n"
        "    UPDATE step_three SET note = 'seen; ok' WHERE id = NEW.id;\n"
        "END;\n"
        "INSERT INTO step_three (id) VALUES (1);\n"
    )
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", _migrations_with(tmp_path, {f"{v3:03d}_three.sql": good}))
    monkeypatch.setattr(migrate_mod, "SCHEMA_VERSION", v3)

    assert migrate(db_path) == v3
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == v3
        assert conn.execute("SELECT note FROM step_three").fetchone()[0] == "seen; ok"
        assert conn.execute("SELECT label FROM pans").fetchone()[0] == "Old"
    finally:
        conn.close()
    backups = list((db_path.parent / "backups" / "pre-migration").glob("*.db"))
    assert [b.name.split("-")[1:3] for b in backups] == [["v1", "to"]]
    assert backups[0].name.startswith(f"chavanni-v1-to-v{v3}-")


def test_pre_migration_backup_is_checked_and_holds_old_state(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    _make_v1_db(db_path)
    before = _snapshot(db_path)

    assert migrate(db_path) == SCHEMA_VERSION

    backups = list((db_path.parent / "backups" / "pre-migration").glob("*.db"))
    assert len(backups) == 1
    assert backups[0].name.startswith(f"chavanni-v1-to-v{SCHEMA_VERSION}-")
    bconn = sqlite3.connect(str(backups[0]))
    try:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        bconn.close()
    assert _snapshot(backups[0]) == before


def test_custom_backups_dir_is_used(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    _make_v1_db(db_path)
    migrate(db_path, backups_dir=tmp_path / "elsewhere")
    assert len(list((tmp_path / "elsewhere" / "pre-migration").glob("chavanni-v1-to-v*.db"))) == 1


def test_no_pre_migration_backup_for_new_or_current_database(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)  # brand-new database
    migrate(db_path)  # already current
    pre = db_path.parent / "backups" / "pre-migration"
    assert not pre.exists() or not any(pre.iterdir())


def test_newer_schema_database_is_refused_by_migrate(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    conn.close()
    with pytest.raises(migrate_mod.MigrationError, match="newer"):
        migrate(db_path)


def test_shipped_migrations_have_no_transaction_control() -> None:
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        for stmt in migrate_mod.split_statements(f.read_text(encoding="utf-8")):
            migrate_mod.check_statement_allowed(stmt, f.name)
