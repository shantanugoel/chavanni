"""Issue #598: a debenture trade must not attach to a share that has no ISIN.

All people, tickers, ISINs and amounts are made up.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.ca_ratios import parse_nse_purpose
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.tax.fund_class import is_indian_share_or_etf_isin

PAN = "ABCDE1234F"
DEBENTURE_ISIN = "INE999A07012"
TRADEBOOK = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,"
    "trade_id,order_id,order_execution_time\n"
    f"TESTCO,{DEBENTURE_ISIN},2025-08-10,NSE,EQ,EQ,sell,false,100,30,3,93,"
    "2025-08-10T10:00:00\n"
).encode()


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection, int]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES (?, 'Asha Example', 1, '2025-01-01')",
            (PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'TB1', ?, '2025-01-01')",
                (PAN,),
            ).lastrowid
        )
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, name, metadata) "
                "VALUES ('equity', NULL, 'TESTCO', 'TESTCO', '{\"indian_listed\": true}')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2024-05-10', '100', '500', '50000', '0', 'manual',
                      'testco-buy', '2024-05-10')
            """,
            (acc, inst),
        )
    return cfg, conn, inst


def test_debenture_isin_is_not_a_share_isin() -> None:
    assert is_indian_share_or_etf_isin(DEBENTURE_ISIN) is False


def test_debenture_sale_does_not_close_share_without_isin(tmp_path: Path) -> None:
    cfg, conn, share_id = _setup(tmp_path)
    preview = preview_import(conn, TRADEBOOK, "tradebook.csv")
    commit_import(
        conn,
        cfg,
        preview,
        TRADEBOOK,
        pan_confirmations={u.account_key: PAN for u in preview.unconfirmed_accounts},
    )

    share = conn.execute(
        "SELECT isin, ticker FROM instruments WHERE id = ?", (share_id,)
    ).fetchone()
    assert share["isin"] in (None, "")
    assert share["ticker"] == "TESTCO"

    holdings = compute_holdings(load_ledger(conn), replay_lots(load_ledger(conn)), pan=PAN)
    share_units = sum(
        (h.units for h in holdings if h.instrument_id == share_id),
        Decimal("0"),
    )
    assert share_units == Decimal("100")

    debenture = conn.execute(
        "SELECT id FROM instruments WHERE isin = ?", (DEBENTURE_ISIN,)
    ).fetchone()
    assert debenture is not None
    assert int(debenture["id"]) != share_id
    conn.close()


def test_bonus_debentures_are_not_a_share_bonus() -> None:
    parsed = parse_nse_purpose("BONUS 1:1 DEBENTURES", event_category="bonus")
    assert parsed.unparseable is True
    assert parsed.bonus_ratio is None

    share_bonus = parse_nse_purpose("BONUS 1:1", event_category="bonus")
    assert share_bonus.unparseable is False
    assert share_bonus.bonus_ratio == ("1", "1")
