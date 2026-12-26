"""Issue #33 follow-ups from #59 and #47: migration backups and restored job rows."""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path

import pytest

from chavanni.core.config import Config
from chavanni.core.db import migrate as migrate_mod
from chavanni.core.db.backup import write_checked_backup
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw
from chavanni.core.db.migrate import MIGRATIONS_DIR, migrate
from chavanni.core.db.restore import restore_database
from chavanni.core.seed_demo import seed_demo_data
from tests.conftest import schema_after


def _migrations_with(tmp_path: Path, extra: dict[str, str]) -> Path:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    for f in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(f, mig_dir / f.name)
    for name, body in extra.items():
        (mig_dir / name).write_text(body, encoding="utf-8")
    return mig_dir


def _pre_files(db_path: Path) -> list[Path]:
    d = db_path.parent / "backups" / "pre-migration"
    return sorted(d.glob("*.db")) if d.exists() else []


def _seed(db_path: Path) -> None:
    conn = connect_rw(db_path)
    try:
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('ABCDE1234F', 'Test', 1, '2026-01-01')"
        )
        conn.execute("COMMIT") if conn.in_transaction else None
    finally:
        conn.close()


def test_checkpoint_lock_backup_warns_and_dedupes_byte_identical_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    _seed(db_path)
    broken = schema_after(SCHEMA_VERSION)
    monkeypatch.setattr(
        migrate_mod,
        "MIGRATIONS_DIR",
        _migrations_with(tmp_path, {f"{broken:03d}_broken.sql": "INSERT INTO missing (x) VALUES (1);"}),
    )
    # The database files cannot be fingerprinted (another connection holds the WAL checkpoint lock).
    monkeypatch.setattr(migrate_mod, "_fingerprint", lambda side, db: None)
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            with pytest.raises(migrate_mod.MigrationError):
                migrate(db_path)
    files = _pre_files(db_path)
    assert len(files) == 1
    warned = "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
    assert "checkpoint" in warned.lower()
    assert "byte-identical" in warned.lower() or "duplicate" in warned.lower()


def test_intermediate_version_is_backed_up_before_later_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    _seed(db_path)
    v_next = schema_after(SCHEMA_VERSION)
    v_last = schema_after(schema_after(SCHEMA_VERSION))
    mig = _migrations_with(
        tmp_path,
        {
            f"{v_next:03d}_first.sql": "CREATE TABLE intermediate_step (x TEXT);\n",
            f"{v_last:03d}_second.sql": "CREATE TABLE later_step (x TEXT);\n",
        },
    )
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", mig)
    monkeypatch.setattr(migrate_mod, "SCHEMA_VERSION", v_last)

    original = migrate_mod._pre_migration_backup

    def move_forward_then_backup(conn, path, backups_dir, old, new):  # noqa: ANN001
        # Another process applies the first pending migration just before our write lock is taken.
        other = sqlite3.connect(str(path), isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("CREATE TABLE intermediate_step (x TEXT)")
            other.execute(f"PRAGMA user_version = {v_next}")
            other.execute("COMMIT")
        finally:
            other.close()
        return original(conn, path, backups_dir, old, new)

    monkeypatch.setattr(migrate_mod, "_pre_migration_backup", move_forward_then_backup)

    assert migrate(db_path) == v_last
    files = [p.name for p in _pre_files(db_path)]
    assert any(name.startswith(f"chavanni-v{v_next}-to-v{v_last}-") for name in files), files
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == v_last
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'later_step'"
        ).fetchone() is not None
    finally:
        conn.close()


def test_restore_marks_running_job_rows_finished(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)
        conn.execute(
            "INSERT INTO job_runs (job_name, status, started_at) "
            "VALUES ('backup', 'running', '2026-12-18T00:00:00+00:00')"
        )
    finally:
        conn.close()
    backup = tmp_path / "mid-job.db"
    conn = connect_rw(cfg.db_path)
    try:
        write_checked_backup(conn, backup)
    finally:
        conn.close()

    restore_database(cfg, backup)

    conn = connect_rw(cfg.db_path)
    try:
        rows = conn.execute(
            "SELECT status, finished_at, error FROM job_runs WHERE job_name = 'backup'"
        ).fetchall()
    finally:
        conn.close()
    assert rows
    for row in rows:
        # The restored file is the copy this run wrote, so the run succeeded.
        assert row["status"] == "ok"
        assert row["finished_at"]
        assert not row["error"]


def test_enospc_on_migration_marker_write_cleans_up_temp_and_backup_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    db_path = tmp_path / "data" / "chavanni.db"
    migrate(db_path)
    _seed(db_path)
    v_next = schema_after(SCHEMA_VERSION)
    monkeypatch.setattr(
        migrate_mod,
        "MIGRATIONS_DIR",
        _migrations_with(tmp_path, {f"{v_next:03d}_extra.sql": "CREATE TABLE extra_tbl (x TEXT);\n"}),
    )
    monkeypatch.setattr(migrate_mod, "SCHEMA_VERSION", v_next)

    real_write_text = Path.write_text

    def fail_enospc(self: Path, data: str, *args, **kwargs):
        if self.name.endswith(".fingerprint.tmp"):
            # Simulate a partial write followed by ENOSPC.
            with self.open("wb") as fh:
                fh.write(b"part")
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_enospc)

    for _ in range(3):
        with pytest.raises(migrate_mod.MigrationError, match="No space left"):
            migrate(db_path)

    pre_dir = db_path.parent / "backups" / "pre-migration"
    assert list(pre_dir.glob("*.tmp")) == []
    assert list(pre_dir.glob("*.fingerprint")) == []
    assert list(pre_dir.glob("*.db")) == []
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        conn.close()
