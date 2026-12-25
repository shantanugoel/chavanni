"""Shared test fixtures."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from chavanni.core.db.connect import EARLY_SCHEMA_VERSION
from chavanni.core.db.connect import SCHEMA_VERSION as CURRENT_SCHEMA_VERSION
from chavanni.core.db.migrate import MIGRATIONS_DIR as REAL_MIGRATIONS_DIR

SYNTHETIC_MIGRATION_SQL = """
-- A synthetic next schema version for the migration-safety tests.
CREATE TABLE migration_next_test (
    id INTEGER PRIMARY KEY,
    note TEXT NOT NULL DEFAULT ''
) STRICT;
"""


def schema_after(version: int) -> int:
    """The number of the migration after `version`; the one that old data uses is skipped."""
    return version + 2 if version + 1 == EARLY_SCHEMA_VERSION else version + 1


def real_migration_files() -> list[tuple[int, Path]]:
    """The shipped migrations as (version, file), in order."""
    return sorted(
        (int(path.name.split("_", 1)[0]), path) for path in REAL_MIGRATIONS_DIR.glob("*.sql")
    )


@dataclass(frozen=True)
class NextMigration:
    """A temporary migrations folder with one synthetic migration after the real ones.

    The app expects the real `SCHEMA_VERSION` plus one, so a database made by the real
    migrations is "older" and needs the synthetic one.
    """

    migrations_dir: Path
    target_version: int

    def make_older_db(self, db_path: Path) -> None:
        """Create a database at the real current schema version, ready to be upgraded."""
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            for version, sql_file in real_migration_files():
                conn.executescript(sql_file.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {version}")
            assert version == CURRENT_SCHEMA_VERSION, (
                "the real migrations must end at SCHEMA_VERSION"
            )
        finally:
            conn.close()

    def write_migration(self, sql: str) -> Path:
        path = self.migrations_dir / f"{self.target_version:03d}_test.sql"
        path.write_text(sql, encoding="utf-8")
        return path


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Optionally select one deterministic shard when CHAVANNI_PYTEST_SHARD=index/total is set."""
    spec = os.environ.get("CHAVANNI_PYTEST_SHARD", "").strip()
    if not spec:
        return
    parts = spec.split("/")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise pytest.UsageError(
            f"Invalid CHAVANNI_PYTEST_SHARD={spec!r}; expected '<1-based index>/<total>'."
        )
    shard_index, shard_total = int(parts[0]), int(parts[1])
    if not (1 <= shard_index <= shard_total):
        raise pytest.UsageError(
            f"Invalid CHAVANNI_PYTEST_SHARD={spec!r}; index must be in 1..{shard_total}."
        )
    if shard_total == 1:
        return
    # Run after pytest's -m/-k filtering (trylast) and round-robin across collected order so heavy
    # files and parametrized families split evenly while xdist workers agree on item ordering.
    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for i, item in enumerate(items):
        if i % shard_total == shard_index - 1:
            selected.append(item)
        else:
            deselected.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


@pytest.fixture(scope="session", autouse=True)
def _no_real_network() -> Iterator[None]:
    """Tests never reach the network: only an explicit MockTransport may answer a request."""
    import httpx

    def _blocked(self, request):  # noqa: ANN001, ANN002
        raise httpx.ConnectError("Network access is disabled in tests.", request=request)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(httpx.HTTPTransport, "handle_request", _blocked)
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_sign_in_file_in_the_real_home(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """On a computer with snaps, `chavanni start` writes its sign-in file to the home folder.

    Session-scoped so module-scoped TestClient teardowns (which call `sweep_handoff_files`)
    never touch the real home directory either.
    """
    from chavanni.web import auth

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(auth, "SNAP_APPS_DIR", tmp_path_factory.mktemp("auth") / "no-snaps")
        yield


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
    """Add a synthetic migration after the real ones and make the app expect that version.

    Used by the migration-safety tests: a database at the real current schema is "older" while
    the code expects one version more, so refusing implicit upgrades, confirmation, backups,
    restore and permissions can still be exercised whatever the real migrations are.
    """
    from chavanni.cli import main as cli_main
    from chavanni.core.db import connect as connect_mod
    from chavanni.core.db import migrate as migrate_mod
    from chavanni.core.db import restore as restore_mod

    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    for sql_file in REAL_MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(sql_file, mig_dir / sql_file.name)
    target = schema_after(CURRENT_SCHEMA_VERSION)
    migration_name = f"{target:03d}_test.sql"
    (mig_dir / migration_name).write_text(SYNTHETIC_MIGRATION_SQL, encoding="utf-8")
    for module in (connect_mod, migrate_mod, restore_mod, cli_main):
        monkeypatch.setattr(module, "SCHEMA_VERSION", target)
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", mig_dir)
    return NextMigration(migrations_dir=mig_dir, target_version=target)
