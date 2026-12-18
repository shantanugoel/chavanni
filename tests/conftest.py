"""Shared test fixtures."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from chavanni.core.db.connect import SCHEMA_VERSION as BASELINE_SCHEMA_VERSION
from chavanni.core.db.migrate import MIGRATIONS_DIR as REAL_MIGRATIONS_DIR

SYNTHETIC_MIGRATION_SQL = """
-- A synthetic next schema version for the migration-safety tests.
CREATE TABLE migration_002_test (
    id INTEGER PRIMARY KEY,
    note TEXT NOT NULL DEFAULT ''
) STRICT;
"""


@dataclass(frozen=True)
class NextMigration:
    """A temporary migrations folder with a synthetic 002_test.sql and SCHEMA_VERSION=2."""

    migrations_dir: Path
    target_version: int

    def make_older_db(self, db_path: Path) -> None:
        """Create a database at the baseline schema version, ready to be upgraded."""
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                (REAL_MIGRATIONS_DIR / "001_initial.sql").read_text(encoding="utf-8")
            )
            conn.execute(f"PRAGMA user_version = {int(BASELINE_SCHEMA_VERSION)}")
        finally:
            conn.close()

    def write_migration(self, sql: str) -> Path:
        path = self.migrations_dir / f"{self.target_version:03d}_test.sql"
        path.write_text(sql, encoding="utf-8")
        return path


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach the network: only an explicit MockTransport may answer a request."""
    import httpx

    def _blocked(self, request):  # noqa: ANN001, ANN002
        raise httpx.ConnectError("Network access is disabled in tests.", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)


@pytest.fixture(autouse=True)
def _normal_umask() -> Iterator[None]:
    """Run every test under the usual umask (022) and undo any umask a test or the CLI sets.

    `chavanni.cli.main.main()` tightens the process umask to 077; without this fixture that would
    leak into later tests and hide files that are created world-readable under a normal umask (#31).
    """
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


@pytest.fixture
def next_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NextMigration:
    """Add a synthetic next migration and make the app expect schema version 2.

    Used by the migration-safety tests: a database at the baseline schema is "older" while the
    code expects version 2, so refusing implicit upgrades, confirmation, backups, restore and
    permissions can still be exercised after the migrations were squashed into one baseline.
    """
    from chavanni.cli import main as cli_main
    from chavanni.core.db import connect as connect_mod
    from chavanni.core.db import migrate as migrate_mod
    from chavanni.core.db import restore as restore_mod

    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    for sql_file in REAL_MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(sql_file, mig_dir / sql_file.name)
    target = BASELINE_SCHEMA_VERSION + 1
    migration_name = f"{target:03d}_test.sql"
    (mig_dir / migration_name).write_text(SYNTHETIC_MIGRATION_SQL, encoding="utf-8")
    for module in (connect_mod, migrate_mod, restore_mod, cli_main):
        monkeypatch.setattr(module, "SCHEMA_VERSION", target)
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", mig_dir)
    return NextMigration(migrations_dir=mig_dir, target_version=target)
