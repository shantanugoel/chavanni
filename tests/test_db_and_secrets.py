"""Database append-only trigger, schema version, and AES-256-GCM secret tests."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from chavanni.core.config import Config
from chavanni.core.db.connect import SchemaVersionError, connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.secrets import SecretKeyError, get_secret, load_master_key, mask_pan, set_secret


def test_ledger_events_append_only_triggers(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    migrate(db_path)
    conn = connect_rw(db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'A', 1, '2026-01-01')"
        )
        acc_id = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES ('demat', 'Zerodha', 'Z1', 'ABCDE1234F', '2026-01-01')"
        ).lastrowid
        inst_id = conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, name) VALUES ('equity', 'INE040A01034', 'HDFCBANK', 'HDFC Bank')"
        ).lastrowid
        ev_id = conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2026-01-10', '10', '1700', '17000', 'manual', 'dk1', '2026-01-10')
            """,
            (acc_id, inst_id),
        ).lastrowid

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE ledger_events SET amount = '99999' WHERE id = ?", (ev_id,))

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM ledger_events WHERE id = ?", (ev_id,))

    conn.close()


def test_schema_version_mismatch_refused(tmp_path: Path) -> None:
    db_path = tmp_path / "badver.db"
    migrate(db_path)
    conn = connect_rw(db_path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()

    with pytest.raises(SchemaVersionError) as exc:
        connect_rw(db_path)
    msg = str(exc.value)
    assert "newer" in msg
    assert "Upgrade Chavanni" in msg
    assert "recreate the database" in msg
    assert "chavanni migrate" not in msg

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA user_version = 0")
    conn.close()
    with pytest.raises(SchemaVersionError) as old_exc:
        connect_rw(db_path)
    assert "chavanni migrate" in str(old_exc.value)


def test_secrets_aes_gcm_and_0600_enforcement(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)

    set_secret(conn, cfg, "cas_primary", "MY_SECRET_PASS")
    assert get_secret(conn, cfg, "cas_primary") == "MY_SECRET_PASS"
    assert get_secret(conn, cfg, "missing") is None

    # AAD binding check: row ciphertext cannot be swapped under another secret name
    row = conn.execute("SELECT nonce, ciphertext FROM secrets WHERE name = 'cas_primary'").fetchone()
    with write_tx(conn):
        conn.execute(
            "INSERT INTO secrets (name, nonce, ciphertext, updated_at) VALUES ('other_name', ?, ?, '2026-01-01')",
            (row["nonce"], row["ciphertext"]),
        )
    with pytest.raises(InvalidTag):
        get_secret(conn, cfg, "other_name")

    # Reject insecure keyfile permissions (0644)
    keyfile = cfg.config_dir / "master.key"
    os.chmod(keyfile, 0o644)
    with pytest.raises(SecretKeyError, match="0600"):
        load_master_key(cfg)
    os.chmod(keyfile, 0o600)
    conn.close()


def test_mask_pan() -> None:
    assert mask_pan("ABCDE1234F") == "******234F"
    assert mask_pan(None) == "****"
