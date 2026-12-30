"""A written-off segregated portfolio publishes a NAV of 0, and that is its real price (#588)."""

from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.amfi import parse_nav_all, sync_amfi_nav
from chavanni.core.ledger.mutations import set_manual_price

AMFI_TEXT = (
    "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n"
    "PPFAS Mutual Fund\n"
    "122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;85.1234;15-Dec-2026\n"
    "999999;INF000X01000;-;Written Off Segregated Portfolio - Direct Plan - Growth;0.00000;15-Dec-2026\n"
    "888888;INF000X01001;-;Impossible Fund - Direct Plan - Growth;-1.00000;15-Dec-2026\n"
)


def _vault(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _hold(conn, isin: str, dedup_key: str) -> int:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('ABCDE1234F', 'Me', 1, '2026-01-01T00:00:00+00:00')"
        )
        account = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES ('mf_folio', 'PPFAS', 'F1', 'ABCDE1234F', '2026-01-01T00:00:00+00:00')"
        ).lastrowid
        instrument = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()["id"]
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
            "price, amount, fees, source_kind, dedup_key, created_at) "
            "VALUES ('BUY', ?, ?, '2026-04-10', '10', '10', '100', '0', 'manual', ?, "
            "'2026-01-01T00:00:00+00:00')",
            (account, instrument, dedup_key),
        )
    return instrument


def test_a_zero_nav_is_kept_and_a_negative_one_is_dropped():
    rows = {row.isin_growth: row for row in parse_nav_all(AMFI_TEXT)}
    assert rows["INF000X01000"].nav == Decimal("0")
    assert "INF000X01001" not in rows


def test_a_held_scheme_with_a_zero_nav_gets_a_zero_price(tmp_path: Path) -> None:
    cfg, conn = _vault(tmp_path)
    sync_amfi_nav(conn, raw_text=AMFI_TEXT)
    instrument = _hold(conn, "INF000X01000", "zero-1")

    result = sync_amfi_nav(conn, raw_text=AMFI_TEXT)

    assert result["prices_upserted"] == 1
    stored = conn.execute(
        "SELECT price, source FROM prices WHERE instrument_id = ?", (instrument,)
    ).fetchone()
    assert Decimal(stored["price"]) == Decimal("0")
    assert stored["source"] == "amfi_nav"
    conn.close()


def test_a_manual_price_of_zero_is_accepted(tmp_path: Path) -> None:
    cfg, conn = _vault(tmp_path)
    sync_amfi_nav(conn, raw_text=AMFI_TEXT)
    instrument = conn.execute("SELECT id FROM instruments WHERE isin = 'INF000X01000'").fetchone()["id"]

    saved = set_manual_price(conn, int(instrument), "2026-12-16", "0")

    assert saved["price"] == "0"
    assert conn.execute(
        "SELECT price FROM prices WHERE instrument_id = ? AND source = 'manual'", (instrument,)
    ).fetchone()["price"] == "0"
    with pytest.raises(ValueError, match="can't be negative"):
        set_manual_price(conn, int(instrument), "2026-12-16", "-1")
    conn.close()
