"""A database made by the previous release (schema v1) must be refused until it is migrated.

The v1 database here is built from `001_initial.sql` alone, which is the file `main` shipped, and
filled with imports committed under the old schema: they left no stored copy of what they held
(no `import_commits` table). All PANs and statements are made up.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.cli import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.connect import SCHEMA_VERSION, SchemaVersionError, connect_rw
from chavanni.core.db.migrate import MIGRATIONS_DIR, migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from test_import_undo_shared_rows import (
    R_BUY1,
    R_BUY2,
    R_INFY,
    R_REL,
    R_SELL,
    _import,
    _setup,
    _state,
    tradebook,
)

FIRST = tradebook(R_BUY1, R_BUY2)
SECOND = tradebook(R_BUY2, R_INFY)  # R_BUY2 is a duplicate of FIRST's row
THIRD = tradebook(R_REL)  # an instrument no old import touched


def _units(conn: sqlite3.Connection) -> dict[str, Decimal]:
    ledger = load_ledger(conn)
    return {h.isin: h.units for h in compute_holdings(ledger, replay_lots(ledger), pan=None)}


def _make_v1_database_with_committed_imports(root: Path) -> Config:
    """Import FIRST and SECOND, then move all rows into a database that has only schema v1."""
    built_cfg, built = _setup(root / "built")
    _import(built, built_cfg, FIRST, "first.csv")
    _import(built, built_cfg, SECOND, "second.csv")
    built.close()

    cfg = Config.load(data_dir=root / "live" / "data", config_dir=root / "live" / "cfg")
    cfg.ensure_dirs()
    conn = sqlite3.connect(str(cfg.db_path), isolation_level=None)
    conn.executescript((MIGRATIONS_DIR / "001_initial.sql").read_text(encoding="utf-8"))
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("ATTACH DATABASE ? AS built", (str(built_cfg.db_path),))
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for table in tables:
        columns = ", ".join(f'"{r[1]}"' for r in conn.execute(f'PRAGMA main.table_info("{table}")'))
        conn.execute(
            f'INSERT OR REPLACE INTO main."{table}" ({columns}) SELECT {columns} FROM built."{table}"'
        )
    conn.execute("DETACH DATABASE built")
    conn.execute("PRAGMA user_version = 1")
    conn.close()
    return cfg


def test_schema_v1_database_is_refused_until_migrated_and_then_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert SCHEMA_VERSION == 2
    assert "import_commits" not in (MIGRATIONS_DIR / "001_initial.sql").read_text(encoding="utf-8")
    cfg = _make_v1_database_with_committed_imports(tmp_path)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))

    # The old database holds the two imports and has no table of stored imports.
    raw = sqlite3.connect(str(cfg.db_path))
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
    assert (
        raw.execute("SELECT count(*) FROM sqlite_master WHERE name = 'import_commits'").fetchone()[0]
        == 0
    )
    assert raw.execute("SELECT count(*) FROM import_files WHERE status = 'committed'").fetchone()[0] == 2
    raw.close()
    before_bytes = cfg.db_path.read_bytes()

    # The app refuses it and changes nothing.
    with pytest.raises(SchemaVersionError):
        connect_rw(cfg.db_path)
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["pans"])
    assert exc.value.code != 0
    assert "chavanni migrate" in capsys.readouterr().err
    assert cfg.db_path.read_bytes() == before_bytes

    # `chavanni migrate` upgrades it; the figures do not change.
    old = sqlite3.connect(str(cfg.db_path))
    old.row_factory = sqlite3.Row
    figures_before = _state(old)
    units_before = _units(old)
    old.close()
    assert units_before == {
        "INE040A01034": Decimal("14"),
        "INE009A01021": Decimal("5"),
    }
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert conn.execute("SELECT count(*) FROM import_commits").fetchone()[0] == 0
    assert _state(conn) == figures_before

    first_id = conn.execute("SELECT id FROM import_files WHERE filename = 'first.csv'").fetchone()[0]
    second_id = conn.execute("SELECT id FROM import_files WHERE filename = 'second.csv'").fetchone()[0]

    # An import that left no stored copy can't be undone, and neither can one that shares an
    # instrument with it. The refusal says so and changes nothing.
    rows_before = conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0]
    with pytest.raises(IngestionError, match="Nothing was changed"):
        reverse_import(conn, first_id)
    _, same_instrument = _import(conn, cfg, tradebook(R_SELL), "again.csv")
    with pytest.raises(IngestionError, match="Nothing was changed"):
        reverse_import(conn, same_instrument.import_file_id)
    assert conn.execute("SELECT count(*) FROM import_files WHERE status = 'reversed'").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] == rows_before + 1

    # Imports committed after the migration are stored in full: undo removes exactly their rows.
    _, third = _import(conn, cfg, THIRD, "third.csv")
    assert _units(conn)["INE002A01018"] == Decimal("4")
    reverse_import(conn, third.import_file_id)
    assert "INE002A01018" not in _units(conn)
    reverse_import(conn, third.import_file_id)  # a second undo does nothing
    assert "INE002A01018" not in _units(conn)
    _import(conn, cfg, THIRD, "third.csv")  # and the file can be imported again
    assert _units(conn)["INE002A01018"] == Decimal("4")
    assert second_id != first_id
    conn.close()
