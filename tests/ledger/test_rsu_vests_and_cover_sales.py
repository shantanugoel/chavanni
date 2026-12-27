"""Tests for RSU vests (INR/USD), net-share withholding, and linked sell-to-cover sales (#331)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.analytics.income import compute_income
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.parsers.standard_statement import parse_standard_statement_dict
from chavanni.core.ingest.pipeline import commit_import, preview_import, preview_statement
from chavanni.core.ingest.pipeline.reread import commit_reread_import, reread_import_preview
from chavanni.core.ingest.pipeline.undo import reverse_import
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_unmatched_sales,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import (
    UNMATCHED_DISPOSAL,
    event_quality,
    holding_quality,
)
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.review_queue import (
    approve_review_item,
    enqueue_transaction_change_set,
    preview_review_item,
)
from chavanni.core.rsu import (
    LINKED_VEST_MISSING_NOTE,
    LINKED_VEST_SHORTAGE_NOTE,
    UNMATCHED_REASON_VEST_AFTER_COVER,
    UNMATCHED_REASON_VEST_AMBIGUOUS,
    UNMATCHED_REASON_VEST_MISSING,
    UNMATCHED_REASON_VEST_SHORTAGE,
)
from chavanni.core.seed_demo import add_sample_examples, refresh_sample_us_data, seed_demo_data
from chavanni.core.tax.gains import realized_gains
from chavanni.mcp.server import TokenScope, create_ext_read_service
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.support.app import mcp_call

PAN_A = "ABCDE1234F"


def _make_env(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Me', 1, '2025-01-01')",
            (PAN_A,),
        )
    return cfg, conn


def _client(cfg: Config, conn: sqlite3.Connection) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(
        create_app(cfg),
        base_url="https://localhost",
        headers={"Origin": "https://localhost"},
    )
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _add_fx(conn: sqlite3.Connection, as_of: str, rate: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO fx_rates (base, quote, as_of, source, rate) "
        "VALUES ('USD', 'INR', ?, 'manual', ?)",
        (as_of, rate),
    )


def _setup_usd_stock(conn: sqlite3.Connection, *, ticker: str = "ACME", isin: str = "US0000010001") -> tuple[int, int]:
    acc_id = int(
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
            "VALUES ('broker', 'E*TRADE', 'ET-1', ?, 'active', '2025-01-01')",
            (PAN_A,),
        ).lastrowid
    )
    inst_id = int(
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('equity', ?, ?, 'NASDAQ', 'Acme Corp', 'USD', '{}')",
            (isin, ticker),
        ).lastrowid
    )
    return acc_id, inst_id


def _insert_ev(
    conn: sqlite3.Connection,
    *,
    acc_id: int,
    inst_id: int,
    event_type: str,
    trade_date: str,
    quantity: str,
    price: str,
    amount: str,
    fees: str = "0",
    currency: str = "USD",
    dedup_key: str,
    detail: dict | None = None,
) -> int:
    return int(
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, 0, ?, '2025-01-01')
            """,
            (
                event_type,
                acc_id,
                inst_id,
                trade_date,
                trade_date,
                quantity,
                price,
                amount,
                fees,
                currency,
                dedup_key,
                json.dumps(detail or {}, sort_keys=True),
            ),
        ).lastrowid
    )


@pytest.mark.parametrize("cover_offset_days", [0, 1, 2])
def test_linked_cover_sale_uses_own_vest_lot_leaving_older_lots_untouched(
    tmp_path: Path, cover_offset_days: int
) -> None:
    """Vest 40 and sell 14 to cover on T, T+1, or T+2: 26 remain at vest cost, older lot untouched."""
    _cfg, conn = _make_env(tmp_path)
    vest_d = date(2025, 5, 15)
    cover_d = vest_d + timedelta(days=cover_offset_days)
    with write_tx(conn):
        for d, rate in (
            ("2024-01-10", "80.00"),
            (vest_d.isoformat(), "85.00"),
            (cover_d.isoformat(), "85.00"),
        ):
            _add_fx(conn, d, rate)
        acc_id, inst_id = _setup_usd_stock(conn)
        # Older lot: 10 shares @ $50 ($500 = ₹40,000)
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="BUY",
            trade_date="2024-01-10",
            quantity="10",
            price="50.00",
            amount="500.00",
            dedup_key="old-buy",
        )
        # Vest: 40 shares @ $100 ($4,000 = ₹340,000)
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date=vest_d.isoformat(),
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vest-1",
            detail={"rsu_vest_key": "etrade:rsu:G1:2025-05-15", "vested_shares": "40"},
        )
        # Cover sale: 14 shares @ $102 on T / T+1 / T+2
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date=cover_d.isoformat(),
            quantity="14",
            price="102.00",
            amount="1428.00",
            dedup_key="cover-1",
            detail={"linked_vest_key": "etrade:rsu:G1:2025-05-15"},
        )

    ledger = load_ledger(conn, as_of=date(2025, 6, 1))
    rep = replay_lots(ledger)
    assert rep.unmatched_disposals == []
    assert len(rep.closed_matches) == 1
    m = rep.closed_matches[0]
    assert m.acq_date == vest_d
    assert m.sell_date == cover_d
    assert m.units == Decimal("14")
    # Cost of 14 shares from vest lot = 14 * $100 * 85 = ₹1,19,000
    assert m.cost_amount == Decimal("119000.00")
    assert m.linked_vest_key == "etrade:rsu:G1:2025-05-15"

    lots = sorted(rep.open_lots, key=lambda lot: lot.acq_date)
    assert len(lots) == 2
    assert lots[0].acq_date == date(2024, 1, 10)
    assert lots[0].remaining_units == Decimal("10")
    assert lots[0].remaining_cost == Decimal("40000.00")
    assert lots[1].acq_date == vest_d
    assert lots[1].remaining_units == Decimal("26")
    # Remaining vest lot cost = 26 * $100 * 85 = ₹2,21,000
    assert lots[1].remaining_cost == Decimal("221000.00")
    conn.close()


@pytest.mark.parametrize("cover_on_ex_date", [False, True])
def test_split_between_vest_and_cover_sale_preserves_link_and_remaining_cost(
    tmp_path: Path, cover_on_ex_date: bool
) -> None:
    """40 vested @ $100 -> 2:1 split -> cover sale of 28 post-split shares leaves 52 @ $50/sh."""
    _cfg, conn = _make_env(tmp_path)
    cover_date = "2025-05-16" if cover_on_ex_date else "2025-05-17"
    with write_tx(conn):
        for d in ("2024-01-10", "2025-05-15", cover_date):
            _add_fx(conn, d, "80.00")
        acc_id, inst_id = _setup_usd_stock(conn)
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="BUY",
            trade_date="2024-01-10",
            quantity="5",
            price="40.00",
            amount="200.00",
            dedup_key="old-buy",
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vest-1",
            detail={"rsu_vest_key": "G-SPLIT:2025-05-15"},
        )
        create_action(
            conn,
            parse_draft(
                instrument_id=inst_id,
                action_kind="SPLIT",
                ex_date="2025-05-16",
                ratio_num="2",
                ratio_den="1",
            ),
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date=cover_date,
            quantity="28",
            price="51.00",
            amount="1428.00",
            dedup_key="cover-post-split",
            detail={"linked_vest_key": "G-SPLIT:2025-05-15"},
        )

    ledger = load_ledger(conn, as_of=date(2025, 6, 1), basis="native")
    rep = replay_lots(ledger)
    assert rep.unmatched_disposals == []
    assert len(rep.closed_matches) == 1
    assert rep.closed_matches[0].units == Decimal("28")
    assert rep.closed_matches[0].cost_amount == Decimal("1400.00")
    lots = sorted(rep.open_lots, key=lambda lot: lot.acq_date)
    assert len(lots) == 2
    assert lots[0].remaining_units == Decimal("10")  # older 5 doubled to 10, untouched
    assert lots[1].remaining_units == Decimal("52")  # 80 post-split - 28 cover = 52
    assert lots[1].remaining_cost == Decimal("2600.00")
    conn.close()


def test_two_vests_same_day_with_ordinary_sale_and_inr_intraday_exclusion(tmp_path: Path) -> None:
    """Two vests on one day keep their own cover sales even alongside an ordinary same-day sale,
    and an INR cover sale never nets against an ordinary same-day BUY."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2025-05-15", "85.00")
        acc_id, inst_id = _setup_usd_stock(conn)
        # Two vests on 2025-05-15 (40 each) + two cover sales (14 and 16) + ordinary sale of 50.
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vest-a",
            detail={"rsu_vest_key": "G-A:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vest-b",
            detail={"rsu_vest_key": "G-B:2025-05-15"},
        )
        # Insert ordinary sale BEFORE cover sales to verify linked-sale day-priority ordering!
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-15",
            quantity="50",
            price="105.00",
            amount="5250.00",
            dedup_key="ord-sell",
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-15",
            quantity="14",
            price="101.00",
            amount="1414.00",
            dedup_key="cover-a",
            detail={"linked_vest_key": "G-A:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-15",
            quantity="16",
            price="102.00",
            amount="1632.00",
            dedup_key="cover-b",
            detail={"linked_vest_key": "G-B:2025-05-15"},
        )

    ledger = load_ledger(conn, as_of=date(2025, 6, 1), basis="native")
    rep = replay_lots(ledger)
    assert rep.unmatched_disposals == []
    assert rep.open_lots == []  # 40+40 - 14 - 16 - 50 = 0
    by_link = {m.linked_vest_key: m for m in rep.closed_matches if m.linked_vest_key}
    assert by_link["G-A:2025-05-15"].units == Decimal("14")
    assert by_link["G-B:2025-05-15"].units == Decimal("16")

    # INR listed share: cover sale on same day as an ordinary BUY must NOT match intraday!
    with write_tx(conn):
        inr_acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
                "VALUES ('broker', 'Zerodha', 'Z1', ?, 'active', '2025-01-01')",
                (PAN_A,),
            ).lastrowid
        )
        inr_inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'INE009A01021', 'INFY', 'NSE', 'Infosys Ltd', 'INR', '{}')"
            ).lastrowid
        )
        _insert_ev(
            conn,
            acc_id=inr_acc,
            inst_id=inr_inst,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="1000.00",
            amount="40000.00",
            currency="INR",
            dedup_key="inr-vest",
            detail={"rsu_vest_key": "INR-G1:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=inr_acc,
            inst_id=inr_inst,
            event_type="BUY",
            trade_date="2025-05-15",
            quantity="10",
            price="1010.00",
            amount="10100.00",
            currency="INR",
            dedup_key="inr-buy",
        )
        _insert_ev(
            conn,
            acc_id=inr_acc,
            inst_id=inr_inst,
            event_type="SELL",
            trade_date="2025-05-15",
            quantity="14",
            price="1005.00",
            amount="14070.00",
            currency="INR",
            dedup_key="inr-cover",
            detail={"linked_vest_key": "INR-G1:2025-05-15"},
        )

    inr_ledger = load_ledger(conn, as_of=date(2025, 6, 1))
    inr_rep = replay_lots(inr_ledger)
    assert [m for m in inr_rep.speculative_matches if m.instrument_id == inr_inst] == []
    inr_lots = [lot for lot in inr_rep.open_lots if lot.instrument_id == inr_inst]
    assert sum((lot.remaining_units for lot in inr_lots), Decimal("0")) == Decimal("36")
    assert any(lot.event_type == "BUY" and lot.remaining_units == Decimal("10") for lot in inr_lots)
    assert any(
        lot.event_type == "RSU_VEST" and lot.remaining_units == Decimal("26") for lot in inr_lots
    )
    conn.close()


def test_undated_opening_lot_does_not_taint_linked_cover_sale(tmp_path: Path) -> None:
    """An undated opening lot still held must not mark a linked cover sale's cost/date unknown."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2025-05-15", "2025-05-17"):
            _add_fx(conn, d, "85.00")
        acc_id, inst_id = _setup_usd_stock(conn)
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="OPENING_LOT",
            trade_date="2025-01-01",
            quantity="5",
            price="0",
            amount="0",
            dedup_key="undated-open",
            detail={"cost_known": False, "acquired_known": False},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vest-u",
            detail={"rsu_vest_key": "G-U:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-17",
            quantity="14",
            price="102.00",
            amount="1428.00",
            dedup_key="cover-u",
            detail={"linked_vest_key": "G-U:2025-05-15"},
        )
    ledger = load_ledger(conn, as_of=date(2025, 6, 1))
    rep = replay_lots(ledger)
    assert len(rep.closed_matches) == 1
    m = rep.closed_matches[0]
    assert m.cost_known is True
    assert m.acquired_known is True
    assert m.order_uncertain is False
    assert m.acq_date == date(2025, 5, 15)
    conn.close()


def test_shortage_and_missing_vest_never_pull_from_older_lots(tmp_path: Path) -> None:
    """Insufficient shares in vest or missing vest reports clear unmatched reason without FIFO theft."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2024-01-10", "2025-05-15", "2025-05-16", "2025-05-17"):
            _add_fx(conn, d, "85.00")
        acc_id, inst_id = _setup_usd_stock(conn)
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="BUY",
            trade_date="2024-01-10",
            quantity="50",
            price="50.00",
            amount="2500.00",
            dedup_key="old-buy",
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="10",
            price="100.00",
            amount="1000.00",
            dedup_key="vest-small",
            detail={"rsu_vest_key": "G-SMALL:2025-05-15"},
        )
        cover_short_id = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="14",
            price="101.00",
            amount="1414.00",
            dedup_key="cover-short",
            detail={"linked_vest_key": "G-SMALL:2025-05-15"},
        )
        cover_missing_id = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-17",
            quantity="6",
            price="102.00",
            amount="612.00",
            dedup_key="cover-missing",
            detail={"linked_vest_key": "G-NOPE:2025-05-17"},
        )

    ledger = load_ledger(conn, as_of=date(2025, 6, 1))
    rep = replay_lots(ledger)
    # Older 50-share lot is completely untouched!
    assert len(rep.open_lots) == 1
    assert rep.open_lots[0].acq_date == date(2024, 1, 10)
    assert rep.open_lots[0].remaining_units == Decimal("50")

    by_eid = {ud.event_id: ud for ud in rep.unmatched_disposals}
    assert by_eid[cover_short_id].units == Decimal("4")
    assert by_eid[cover_short_id].unmatched_reason == UNMATCHED_REASON_VEST_SHORTAGE
    assert by_eid[cover_missing_id].units == Decimal("6")
    assert by_eid[cover_missing_id].unmatched_reason == UNMATCHED_REASON_VEST_MISSING

    unmatched_sales = {s.event_id: s for s in compute_unmatched_sales(ledger, rep)}
    assert unmatched_sales[cover_short_id].cause == LINKED_VEST_SHORTAGE_NOTE
    assert unmatched_sales[cover_missing_id].cause == LINKED_VEST_MISSING_NOTE

    ev_short = next(e for e in ledger.listed_events if e.id == cover_short_id)
    ev_miss = next(e for e in ledger.listed_events if e.id == cover_missing_id)
    assert any(
        r.code == UNMATCHED_DISPOSAL and LINKED_VEST_SHORTAGE_NOTE in r.detail
        for r in event_quality(ledger, ev_short, replay=rep).reasons
    )
    assert any(
        r.code == UNMATCHED_DISPOSAL and LINKED_VEST_MISSING_NOTE in r.detail
        for r in event_quality(ledger, ev_miss, replay=rep).reasons
    )
    h = compute_holdings(ledger, rep)[0]
    hq = holding_quality(ledger, h, replay=rep)
    assert any(r.code == UNMATCHED_DISPOSAL for r in hq.reasons)
    gains = realized_gains(ledger, fy="2025-26", pan=PAN_A, replay=rep)
    unmatched_inc = {r.sell_event_id: r for r in gains.incomplete_rows if r.lot_id is None}
    assert LINKED_VEST_SHORTAGE_NOTE in unmatched_inc[cover_short_id].note
    assert UNMATCHED_DISPOSAL in unmatched_inc[cover_short_id].reasons
    assert LINKED_VEST_MISSING_NOTE in unmatched_inc[cover_missing_id].note
    assert UNMATCHED_DISPOSAL in unmatched_inc[cover_missing_id].reasons
    conn.close()


def test_moved_vest_lot_preserves_rsu_vest_key_for_cover_sale(tmp_path: Path) -> None:
    """Transferring vested shares to another account preserves rsu_vest_key for linked cover sales."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2024-01-10", "2025-05-15", "2025-05-16", "2025-05-17"):
            _add_fx(conn, d, "85.00")
        acc1, inst_id = _setup_usd_stock(conn)
        acc2 = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
                "VALUES ('broker', 'Charles Schwab', 'CS-2', ?, 'active', '2025-01-01')",
                (PAN_A,),
            ).lastrowid
        )
        # Older lot in acc2 should NOT be touched
        _insert_ev(
            conn,
            acc_id=acc2,
            inst_id=inst_id,
            event_type="BUY",
            trade_date="2024-01-10",
            quantity="20",
            price="50.00",
            amount="1000.00",
            dedup_key="old-acc2",
        )
        # Vest in acc1, then transfer all 40 shares from acc1 -> acc2
        _insert_ev(
            conn,
            acc_id=acc1,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vest-move",
            detail={"rsu_vest_key": "G-MOVE:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc1,
            inst_id=inst_id,
            event_type="TRANSFER_OUT",
            trade_date="2025-05-16",
            quantity="40",
            price="0",
            amount="0",
            dedup_key="move-out",
        )
        _insert_ev(
            conn,
            acc_id=acc2,
            inst_id=inst_id,
            event_type="TRANSFER_IN",
            trade_date="2025-05-16",
            quantity="40",
            price="0",
            amount="0",
            dedup_key="move-in",
        )
        # Cover sale in acc2 on the next day must consume the moved vest lot, not the older 2024 lot
        _insert_ev(
            conn,
            acc_id=acc2,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-17",
            quantity="14",
            price="102.00",
            amount="1428.00",
            dedup_key="cover-after-move",
            detail={"linked_vest_key": "G-MOVE:2025-05-15"},
        )

    rep = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep.unmatched_disposals == []
    cover_matches = [m for m in rep.closed_matches if m.sell_event_type == "SELL"]
    assert len(cover_matches) == 1
    assert cover_matches[0].acq_date == date(2025, 5, 15)
    assert cover_matches[0].rsu_vest_key == "G-MOVE:2025-05-15"
    assert cover_matches[0].cost_amount == Decimal("1400.00")
    open_by_acq = {lot.acq_date: lot.remaining_units for lot in rep.open_lots}
    assert open_by_acq == {date(2024, 1, 10): Decimal("20"), date(2025, 5, 15): Decimal("26")}
    conn.close()


def test_withheld_shares_record_net_received_only_and_keep_salary_tax_out_of_ftc(
    tmp_path: Path,
) -> None:
    """26 of 40 shares at ₹1,000 cost ₹26,000 (not ₹40,000), not a sale, never foreign dividend tax."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2025-05-15", "85.00")
    client = _client(cfg, conn)

    # INR withheld vest via manual API
    r_inr = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "INR",
            "name": "Example India Ltd",
            "isin": "INE009A01021",
            "ticker": "INFY",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "withheld_shares": "14",
            "price": "1000.00",
            "fees": "0",
        },
    )
    assert r_inr.status_code == 200, r_inr.text
    inr_inst = r_inr.json()["instrument_id"]

    # USD withheld vest with salary_tax_withheld and employer_tax_inr_per_share
    r_usd = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "withheld_shares": "14",
            "price": "100.00",
            "salary_tax_withheld": "1400.00",
            "employer_tax_inr_per_share": "8550.00",
            "fees": "0",
        },
    )
    assert r_usd.status_code == 200, r_usd.text
    usd_inst = r_usd.json()["instrument_id"]

    ledger = load_ledger(conn, as_of=date(2025, 6, 1))
    rep = replay_lots(ledger)
    assert rep.closed_matches == []  # withheld shares are NEVER a sale!
    by_inst = {h.instrument_id: h for h in compute_holdings(ledger, rep)}
    assert by_inst[inr_inst].units == Decimal("26")
    assert by_inst[inr_inst].cost_basis == Decimal("26000.00")
    assert by_inst[usd_inst].units == Decimal("26")
    # 26 * $100 * 85 = ₹2,21,000
    assert by_inst[usd_inst].cost_basis == Decimal("221000.00")

    # employer_tax_inr_per_share stays INR (not FX-multiplied); salary_tax_withheld converts on book.
    usd_ev = next(e for e in ledger.events if e.instrument_id == usd_inst)
    assert Decimal(str(usd_ev.detail["employer_tax_inr_per_share"])) == Decimal("8550.00")
    assert Decimal(str(usd_ev.detail["salary_tax_withheld"])) == Decimal("119000.00")
    assert Decimal(str(usd_ev.raw_detail["salary_tax_withheld"])) == Decimal("1400")

    # Salary tax withheld never appears in income / foreign dividend tax credit!
    inc = compute_income(ledger, fy="2025-26", pan=PAN_A)
    assert inc.events == []
    assert inc.total_income == Decimal("0.00")
    assert all(e.foreign_tax_withheld is None for e in inc.events)

    # MCP returns raw currency detail fields
    svc = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp_evs = svc.list_events(instrument_id=usd_inst)["rows"]
    assert len(mcp_evs) == 1
    assert mcp_evs[0]["vested_shares"] == "40"
    assert mcp_evs[0]["withheld_shares"] == "14"
    assert mcp_evs[0]["salary_tax_withheld"] == "1400"
    assert mcp_evs[0]["employer_tax_inr_per_share"] == "8550"
    assert mcp_evs[0]["rsu_vest_key"]

    # Rejects withheld_shares >= vested_shares and combining withheld + cover sale
    r_bad1 = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "withheld_shares": "40",
            "price": "100.00",
        },
    )
    assert r_bad1.status_code == 400
    r_bad2 = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "withheld_shares": "10",
            "price": "100.00",
            "cover_sale_date": "2025-05-16",
            "cover_sale_shares": "4",
            "cover_sale_price": "100.00",
        },
    )
    assert r_bad2.status_code == 400
    conn.close()


def test_manual_cover_sale_delete_edit_and_change_set_guards(tmp_path: Path) -> None:
    """Manual cover sale save/retry, vest-delete expansion, edit validation, and change-set guards."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2025-05-15", "2025-05-16", "2025-05-22", "2025-05-23"):
            _add_fx(conn, d, "85.00")
    client = _client(cfg, conn)

    # Rejects cover sale dated before vest
    r_early = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-16",
            "vested_shares": "40",
            "price": "100.00",
            "cover_sale_date": "2025-05-15",
            "cover_sale_shares": "14",
            "cover_sale_price": "102.00",
        },
    )
    assert r_early.status_code == 400

    # Atomic vest + cover sale with idempotent save_key
    body = {
        "pan": PAN_A,
        "save_key": "k-rsu-vest-1",
        "kind": "equity",
        "currency": "USD",
        "name": "Acme Corp",
        "isin": "US0000010001",
        "ticker": "ACME",
        "event_type": "RSU_VEST",
        "trade_date": "2025-05-15",
        "vested_shares": "40",
        "price": "100.00",
        "employer_tax_inr_per_share": "8520.00",
        "cover_sale_date": "2025-05-16",
        "cover_sale_shares": "14",
        "cover_sale_price": "102.00",
        "cover_sale_fees": "1.00",
    }
    r1 = client.post("/api/manual-events", json=body)
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/manual-events", json=body)
    assert r2.status_code == 200
    assert r1.json()["event_ids"] == r2.json()["event_ids"]
    vest_id, cover_id = r1.json()["event_ids"]

    # Edit guard: cannot change vest event_type while cover sale is linked, nor move vest past cover
    assert (
        client.patch(f"/api/events/{vest_id}", json={"event_type": "BUY"}).status_code == 400
    )
    assert (
        client.patch(f"/api/events/{vest_id}", json={"trade_date": "2025-05-20"}).status_code
        == 400
    )
    assert (
        client.patch(f"/api/events/{cover_id}", json={"trade_date": "2025-05-14"}).status_code
        == 400
    )

    # Editing net-vest quantity keeps FMV intact (recomputes amount) & checks vested/withheld
    r_net = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "withheld_shares": "14",
            "price": "100.00",
        },
    )
    assert r_net.status_code == 200, r_net.text
    net_id = r_net.json()["event_id"]
    # Changing quantity to 30 without updating vested/withheld fails consistency
    assert client.patch(f"/api/events/{net_id}", json={"quantity": "30"}).status_code == 400
    # Changing quantity + withheld_shares together keeps FMV $100 -> amount $3,000!
    r_upd = client.patch(
        f"/api/events/{net_id}", json={"quantity": "30", "withheld_shares": "10"}
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["price"] == "100.00"
    assert r_upd.json()["amount"] == "3000.00"
    assert r_upd.json()["withheld_shares"] == "10"
    net_id = r_upd.json()["id"]
    # Changing an unlinked vest to BUY clears RSU-only keys cleanly
    r_buy = client.patch(f"/api/events/{net_id}", json={"event_type": "BUY"})
    assert r_buy.status_code == 200, r_buy.text
    assert r_buy.json()["rsu_vest_key"] is None
    assert r_buy.json()["withheld_shares"] is None

    # Change-set delete proposal on vest freezes linked cover sale & blocks unticking cover alone
    receipt = enqueue_transaction_change_set(
        conn,
        producer="mcp_stdio",
        producer_label="Test",
        title="Delete RSU vest and cover sale",
        changes=[
            {
                "op": "transaction_delete",
                "event_id": vest_id,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "40",
                    "price": "100.00",
                    "amount": "4000.00",
                    "fees": "0",
                },
            },
            {
                "op": "transaction_delete",
                "event_id": cover_id,
                "expected": {
                    "event_type": "SELL",
                    "trade_date": "2025-05-16",
                    "quantity": "14",
                    "price": "102.00",
                    "amount": "1428.00",
                    "fees": "1.00",
                },
            },
        ],
    )
    item_id = int(
        conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?", (receipt.submission_id,)
        ).fetchone()[0]
    )
    # Unticking cover sale while keeping vest ticked is blocked
    prev_bad = preview_review_item(
        conn, cfg, item_id, owner_choices={"excluded_indices": [1]}
    )
    assert prev_bad["change_set_preview"]["blocking_errors"]
    # Unticking vest while keeping cover sale ticked IS allowed (deletes only cover sale!)
    prev_cover_only = preview_review_item(
        conn, cfg, item_id, owner_choices={"excluded_indices": [0]}
    )
    assert not prev_cover_only["change_set_preview"]["blocking_errors"]
    approve_review_item(
        conn,
        cfg,
        item_id,
        preview_revision=prev_cover_only["preview_revision"],
        owner_choices={"excluded_indices": [0]},
    )
    # Vest remains active, cover sale deleted
    rem = load_ledger(conn, as_of=date(2025, 6, 1))
    assert any(e.id == vest_id for e in rem.listed_events)
    assert not any(e.id == cover_id for e in rem.listed_events)

    # Create another vest + cover sale, then delete the vest directly -> deletes both!
    r_pair = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "20",
            "price": "100.00",
            "cover_sale_date": "2025-05-16",
            "cover_sale_shares": "7",
            "cover_sale_price": "101.00",
        },
    )
    assert r_pair.status_code == 200
    v2_id, c2_id = r_pair.json()["event_ids"]
    r_del = client.delete(f"/api/events/{v2_id}")
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["reversed_events"] == 2
    assert "linked cover sale" in (r_del.json()["message"] or "").lower()
    after_del = load_ledger(conn, as_of=date(2025, 6, 1))
    assert not any(e.id in (v2_id, c2_id) for e in after_del.listed_events)
    conn.close()


def test_csv_dedup_reread_cross_file_undo_and_archive_roundtrip(tmp_path: Path) -> None:
    """Chavanni CSV keeps same-day keyed vests distinct, heals across file order/undo, rereads & archives."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2024-01-10", "2025-05-15", "2025-05-16", "2025-05-19"):
            _add_fx(conn, d, "85.00")

    header = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,currency,"
        "quantity,price,amount,fees,rsu_vest_key,linked_vest_key,vested_shares,withheld_shares,"
        "employer_tax_inr_per_share,grant_number,vest_date\n"
    )
    # File 1: cover sale arrives FIRST (before vest file!) + older buy
    file_sales = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,BUY,2024-01-10,USD,50,50,2500,0,,,,,,,\n"
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-16,USD,14,102,1428,0,,G-A:2025-05-15,,,,G-A,2025-05-15\n"
    ).encode()
    # File 2: two identical same-day vests with distinct keys (G-A and G-B)
    file_vests = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-15,USD,40,100,4000,0,G-A:2025-05-15,,40,,8500,G-A,2025-05-15\n"
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-15,USD,40,100,4000,0,G-B:2025-05-15,,40,,8500,G-B,2025-05-15\n"
    ).encode()

    p1 = preview_statement(conn, parse_chavanni_csv(file_sales), _sha(file_sales), "sales.csv")
    c1 = commit_import(conn, cfg, p1, file_sales)
    assert c1.inserted_events == 2
    # Cover sale is unresolved (vest missing), older 50 shares untouched!
    rep1 = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1)))
    assert len(rep1.unmatched_disposals) == 1
    assert rep1.unmatched_disposals[0].unmatched_reason == UNMATCHED_REASON_VEST_MISSING
    assert rep1.open_lots[0].remaining_units == Decimal("50")

    # Import vests file: BOTH same-day vests inserted (no dedup drop, no same-day conflict!)
    p2 = preview_statement(conn, parse_chavanni_csv(file_vests), _sha(file_vests), "vests.csv")
    assert not any(d.status == "conflict" for d in p2.diff_events)
    c2 = commit_import(conn, cfg, p2, file_vests)
    assert c2.inserted_events == 2
    rep2 = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep2.unmatched_disposals == []
    assert len(rep2.closed_matches) == 1
    assert rep2.closed_matches[0].linked_vest_key == "G-A:2025-05-15"
    # Remaining: 50 (old buy) + 26 (G-A) + 40 (G-B) = 116
    assert sum((lot.remaining_units for lot in rep2.open_lots), Decimal("0")) == Decimal("116")

    # Read this file again keeps the link intact!
    rr_prev, rr_bytes, rr_ctx = reread_import_preview(conn, cfg, int(c2.import_file_id))
    commit_reread_import(conn, cfg, rr_prev, rr_bytes, rr_ctx)
    rep_rr = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep_rr.unmatched_disposals == []
    assert sum((lot.remaining_units for lot in rep_rr.open_lots), Decimal("0")) == Decimal("116")

    # Edit vest employer_tax_inr_per_share, then undo vests -> cover returns to missing -> re-import heals!
    vest_row = conn.execute(
        "SELECT id FROM ledger_events WHERE event_type = 'RSU_VEST' AND detail LIKE '%G-A%' "
        "AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type='REVERSAL' AND r.related_event_id=ledger_events.id)"
    ).fetchone()
    assert vest_row is not None
    edit_event(conn, int(vest_row["id"]), employer_tax_inr_per_share="8600.00")
    new_imp_id = int(
        conn.execute(
            "SELECT import_file_id FROM ledger_events WHERE event_type = 'RSU_VEST' "
            "AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type='REVERSAL' AND r.related_event_id=ledger_events.id) "
            "LIMIT 1"
        ).fetchone()[0]
    )
    reverse_import(conn, new_imp_id)
    rep_undo = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1)))
    assert len(rep_undo.unmatched_disposals) == 1
    assert rep_undo.unmatched_disposals[0].unmatched_reason == UNMATCHED_REASON_VEST_MISSING

    p2_again = preview_statement(conn, parse_chavanni_csv(file_vests), _sha(file_vests), "vests.csv")
    c2_again = commit_import(conn, cfg, p2_again, file_vests)
    assert c2_again.inserted_events == 2
    rep_healed = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep_healed.unmatched_disposals == []

    # Re-uploading an unlinked sale that now carries linked_vest_key shows as a conflict, not duplicate
    file_unlinked = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-19,USD,5,102,510,0,,,,,,,\n"
    ).encode()
    file_now_linked = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-19,USD,5,102,510,0,,G-B:2025-05-15,,,,G-B,2025-05-15\n"
    ).encode()
    pu = preview_statement(
        conn, parse_chavanni_csv(file_unlinked), _sha(file_unlinked), "unlinked.csv"
    )
    cu = commit_import(conn, cfg, pu, file_unlinked)
    assert cu.inserted_events == 1
    pl = preview_statement(
        conn, parse_chavanni_csv(file_now_linked), _sha(file_now_linked), "linked.csv"
    )
    assert any(d.status == "conflict" for d in pl.diff_events)  # NOT silently dropped as duplicate!

    # Archive export & restore preserves RSU links cleanly
    zip_bytes = export_ledger_archive(conn)
    cfg2 = Config.load(
        data_dir=tmp_path / "restored" / "data", config_dir=tmp_path / "restored" / "config"
    )
    cfg2.ensure_dirs()
    migrate(cfg2.db_path)
    conn2 = connect_rw(cfg2.db_path)
    arch_prev = preview_import(conn2, zip_bytes, "chavanni-export.zip")
    commit_import(conn2, cfg2, arch_prev, zip_bytes)
    rep_restored = replay_lots(load_ledger(conn2, as_of=date(2025, 6, 1), basis="native"))
    assert rep_restored.unmatched_disposals == []
    assert any(m.linked_vest_key == "G-A:2025-05-15" for m in rep_restored.closed_matches)
    conn2.close()
    conn.close()


def test_sample_data_includes_rsu_holding_and_refreshes_both_us_shares(tmp_path: Path) -> None:
    """Sample Data seeds an RSU holding with a linked cover sale and refreshes both US prices."""
    cfg = replace(
        Config.load(data_dir=tmp_path / "sdata", config_dir=tmp_path / "sconf"),
        sample_mode=True,
    )
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    add_sample_examples(conn, cfg)

    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    holdings = {h.isin: h for h in compute_holdings(ledger, rep)}
    assert "US0378331005" in holdings  # Apple Inc
    assert "US5949181045" in holdings  # Microsoft Corp (RSU example)
    msft = holdings["US5949181045"]
    # Older 10-share lot + 40 vested - 14 cover = 36 shares
    assert msft.units == Decimal("36")
    assert msft.market_value is not None
    assert any(m.linked_vest_key == "demo:rsu:MSFT-2026:1" for m in rep.closed_matches)

    # Refresh 5 days later keeps both Apple and Microsoft fresh
    future_day = today_ist() + timedelta(days=5)
    refresh_sample_us_data(conn, today=future_day)
    for isin in ("US0378331005", "US5949181045"):
        max_px = conn.execute(
            "SELECT MAX(p.as_of) FROM prices p JOIN instruments i ON i.id = p.instrument_id "
            "WHERE i.isin = ? AND p.source = 'yahoo_us'",
            (isin,),
        ).fetchone()[0]
        assert max_px == future_day.isoformat()
    conn.close()


def test_cross_owner_isolation_and_multi_tranche_delete(tmp_path: Path) -> None:
    """Deleting PAN A's vest never touches PAN B's cover sale; multi-tranche keeps covers until last vest goes."""
    pan_b = "FGHIJ5678K"
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2025-05-15", "2025-05-16", "2025-05-22", "2025-05-23"):
            _add_fx(conn, d, "85.00")
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Spouse', 0, '2025-01-01')",
            (pan_b,),
        )
        acc_a, inst_id = _setup_usd_stock(conn)
        acc_b = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
                "VALUES ('broker', 'E*TRADE', 'ET-B', ?, 'active', '2025-01-01')",
                (pan_b,),
            ).lastrowid
        )
        # Both PANs hold identical vest key G1:2025-05-15 with 40 vested and 14 sold to cover.
        vest_a = _insert_ev(
            conn,
            acc_id=acc_a,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="va",
            detail={"rsu_vest_key": "G1:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc_a,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="14",
            price="101.00",
            amount="1414.00",
            dedup_key="ca",
            detail={"linked_vest_key": "G1:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc_b,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="vb",
            detail={"rsu_vest_key": "G1:2025-05-15"},
        )
        _insert_ev(
            conn,
            acc_id=acc_b,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="14",
            price="101.00",
            amount="1414.00",
            dedup_key="cb",
            detail={"linked_vest_key": "G1:2025-05-15"},
        )
        # PAN A also has a two-tranche same-date vest sharing key G2:2025-05-15
        tranche_1 = _insert_ev(
            conn,
            acc_id=acc_a,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="10",
            price="100.00",
            amount="1000.00",
            dedup_key="t1",
            detail={"rsu_vest_key": "G2:2025-05-15"},
        )
        tranche_2 = _insert_ev(
            conn,
            acc_id=acc_a,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="20",
            price="100.00",
            amount="2000.00",
            dedup_key="t2",
            detail={"rsu_vest_key": "G2:2025-05-15"},
        )
        cover_t = _insert_ev(
            conn,
            acc_id=acc_a,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="15",
            price="101.00",
            amount="1515.00",
            dedup_key="ct",
            detail={"linked_vest_key": "G2:2025-05-15"},
        )

    client = _client(cfg, conn)
    # Deleting PAN A's vest reverses ONLY PAN A's vest + cover (2 rows), leaving PAN B at 26 shares.
    r_del_a = client.delete(f"/api/events/{vest_a}")
    assert r_del_a.status_code == 200, r_del_a.text
    assert r_del_a.json()["reversed_events"] == 2
    ledger = load_ledger(conn, as_of=date(2025, 6, 1))
    rep = replay_lots(ledger)
    hs_b = [h for h in compute_holdings(ledger, rep, pan=pan_b) if h.instrument_id == inst_id]
    assert len(hs_b) == 1 and hs_b[0].units == Decimal("26")

    # Deleting one tranche of G2 keeps cover_t because tranche_2 still survives!
    r_del_t1 = client.delete(f"/api/events/{tranche_1}")
    assert r_del_t1.status_code == 200, r_del_t1.text
    assert r_del_t1.json()["reversed_events"] == 1
    rem_ids = {e.id for e in load_ledger(conn, as_of=date(2025, 6, 1)).listed_events}
    assert cover_t in rem_ids and tranche_2 in rem_ids

    # Deleting the final tranche of G2 now cascades to cover_t too!
    r_del_t2 = client.delete(f"/api/events/{tranche_2}")
    assert r_del_t2.status_code == 200, r_del_t2.text
    assert r_del_t2.json()["reversed_events"] == 2
    rem_ids2 = {e.id for e in load_ledger(conn, as_of=date(2025, 6, 1)).listed_events}
    assert cover_t not in rem_ids2
    conn.close()


def test_quantity_edit_no_invented_withholding_double_withholding_and_pricing_guards(
    tmp_path: Path,
) -> None:
    """Quantity edits never invent withholding; double withholding, zero cover price, loose vest pricing,
    and save_key omitted-qty collisions are all refused."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2025-05-15", "2025-05-16", "2025-05-22", "2025-05-23"):
            _add_fx(conn, d, "85.00")
    client = _client(cfg, conn)

    # 1. Ordinary vest (no withholding): quantity edit 40->35 and 35->45 moves vested_shares, no withholding!
    r_vest = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "save_key": "k-qty-omitted-vs-1",
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "price": "100.00",
        },
    )
    assert r_vest.status_code == 200, r_vest.text
    vid = r_vest.json()["event_id"]

    # Same save_key with explicit quantity="1" must be refused (not collide with omitted quantity=40!)
    r_clash = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "save_key": "k-qty-omitted-vs-1",
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "quantity": "1",
            "vested_shares": "40",
            "price": "100.00",
        },
    )
    assert r_clash.status_code == 400

    r_down = client.patch(f"/api/events/{vid}", json={"quantity": "35"})
    assert r_down.status_code == 200, r_down.text
    assert r_down.json()["vested_shares"] == "35"
    assert r_down.json()["withheld_shares"] is None
    assert r_down.json()["amount"] == "3500.00"
    vid = r_down.json()["id"]

    r_up = client.patch(f"/api/events/{vid}", json={"quantity": "45"})
    assert r_up.status_code == 200, r_up.text
    assert r_up.json()["vested_shares"] == "45"
    assert r_up.json()["withheld_shares"] is None
    vid = r_up.json()["id"]

    # Structured vest pricing check refuses 45 @ $110 with $4,900 (bypasses 2% if loose!)
    r_bad_px = client.patch(f"/api/events/{vid}", json={"price": "110.00", "amount": "4900.00"})
    assert r_bad_px.status_code == 400

    # 2. Double withholding refused on POST (vested=40, qty=26, cover=14)
    r_dbl = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "quantity": "26",
            "price": "100.00",
            "cover_sale_date": "2025-05-16",
            "cover_sale_shares": "14",
            "cover_sale_price": "102.00",
        },
    )
    assert r_dbl.status_code == 400

    # 3. Zero cover sale price refused on POST
    r_zero_cover = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "price": "100.00",
            "cover_sale_date": "2025-05-16",
            "cover_sale_shares": "14",
            "cover_sale_price": "0",
        },
    )
    assert r_zero_cover.status_code == 400

    # 4. Double withholding refused on PATCH (adding withheld_shares to a vest with linked cover sale)
    r_pair = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "price": "100.00",
            "cover_sale_date": "2025-05-16",
            "cover_sale_shares": "14",
            "cover_sale_price": "102.00",
        },
    )
    assert r_pair.status_code == 200, r_pair.text
    v_pair, c_pair = r_pair.json()["event_ids"]
    assert (
        client.patch(
            f"/api/events/{v_pair}", json={"quantity": "26", "withheld_shares": "14"}
        ).status_code
        == 400
    )

    # 5. Change set editing a cover sale AND deleting its vest is blocked (never creates un-undoable batch)
    receipt = enqueue_transaction_change_set(
        conn,
        producer="mcp_stdio",
        producer_label="Test",
        title="Contradictory edit cover + delete vest",
        changes=[
            {
                "op": "transaction_edit",
                "event_id": c_pair,
                "expected": {
                    "event_type": "SELL",
                    "trade_date": "2025-05-16",
                    "quantity": "14",
                    "price": "102.00",
                    "amount": "1428.00",
                    "fees": "0",
                },
                "changes": {"fees": "2.00"},
            },
            {
                "op": "transaction_delete",
                "event_id": v_pair,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "40",
                    "price": "100.00",
                    "amount": "4000.00",
                    "fees": "0",
                },
            },
        ],
    )
    item_id = int(
        conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?", (receipt.submission_id,)
        ).fetchone()[0]
    )
    prev_cs = preview_review_item(conn, cfg, item_id)
    assert prev_cs["change_set_preview"]["blocking_errors"]
    assert prev_cs["change_set_preview"]["can_apply"] is False

    # 6. MCP change set can edit RSU fields (employer_tax_inr_per_share) and quantity without inventing withholding
    receipt_edit = enqueue_transaction_change_set(
        conn,
        producer="mcp_stdio",
        producer_label="Test",
        title="Update RSU vest employer value and qty",
        changes=[
            {
                "op": "transaction_edit",
                "event_id": vid,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "45",
                    "price": "100.00",
                    "amount": "4500.00",
                    "fees": "0",
                },
                "changes": {"quantity": "30", "employer_tax_inr_per_share": "8550.00"},
            }
        ],
    )
    edit_item_id = int(
        conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?",
            (receipt_edit.submission_id,),
        ).fetchone()[0]
    )
    prev_edit = preview_review_item(conn, cfg, edit_item_id)
    assert prev_edit["change_set_preview"]["can_apply"] is True
    approve_review_item(conn, cfg, edit_item_id, preview_revision=prev_edit["preview_revision"])
    after_ev = next(
        e
        for e in load_ledger(conn, as_of=date(2025, 6, 1)).listed_events
        if e.raw_detail.get("employer_tax_inr_per_share") == "8550"
    )
    assert after_ev.quantity == Decimal("30")
    assert after_ev.raw_detail.get("withheld_shares") is None
    assert after_ev.raw_detail.get("vested_shares") == "30"

    # 7. Editing BUY -> RSU_VEST assigns a linkable rsu_vest_key automatically
    r_buy = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "BUY",
            "trade_date": "2025-05-15",
            "quantity": "10",
            "price": "100.00",
            "amount": "1000.00",
        },
    )
    assert r_buy.status_code == 200
    r_to_vest = client.patch(
        f"/api/events/{r_buy.json()['event_id']}", json={"event_type": "RSU_VEST"}
    )
    assert r_to_vest.status_code == 200
    assert r_to_vest.json()["rsu_vest_key"]
    conn.close()


def test_ambiguous_different_date_keys_merger_shortage_pan_redaction_and_sold_out_note(
    tmp_path: Path,
) -> None:
    """Ambiguous multi-date vest keys never consume older vests; merger shortage reports shortage
    (not missing); PANs in grant/key are masked in MCP; fully matched sold-out holding has clean note."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2025-04-15", "2025-05-15", "2025-05-16", "2025-06-01", "2025-06-02"):
            _add_fx(conn, d, "85.00")
        acc_id, inst_id = _setup_usd_stock(conn)
        # Legacy DB with two different-date vests sharing key K-AMB -> must NOT silently consume April ($50)!
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-04-15",
            quantity="20",
            price="50.00",
            amount="1000.00",
            dedup_key="amb-apr",
            detail={"rsu_vest_key": "K-AMB", "grant_number": PAN_A},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="20",
            price="100.00",
            amount="2000.00",
            dedup_key="amb-may",
            detail={"rsu_vest_key": "K-AMB"},
        )
        cover_amb = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="14",
            price="102.00",
            amount="1428.00",
            dedup_key="cover-amb",
            detail={"linked_vest_key": "K-AMB"},
        )
        # Cover dated before vest -> reports UNMATCHED_REASON_VEST_AFTER_COVER
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-16",
            quantity="10",
            price="100.00",
            amount="1000.00",
            dedup_key="late-vest",
            detail={"rsu_vest_key": "K-LATE"},
        )
        cover_early = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-15",
            quantity="5",
            price="101.00",
            amount="505.00",
            dedup_key="early-cover",
            detail={"linked_vest_key": "K-LATE"},
        )

    ledger = load_ledger(conn, as_of=date(2025, 6, 10), basis="native")
    rep = replay_lots(ledger)
    ud_by_id = {ud.event_id: ud for ud in rep.unmatched_disposals}
    assert ud_by_id[cover_amb].unmatched_reason == UNMATCHED_REASON_VEST_AMBIGUOUS
    assert ud_by_id[cover_amb].units == Decimal("14")
    assert ud_by_id[cover_early].unmatched_reason == UNMATCHED_REASON_VEST_AFTER_COVER

    # MCP redacts PAN-shaped text in grant_number / rsu_vest_key
    svc = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    rows = svc.list_events(instrument_id=inst_id)["rows"]
    assert all(PAN_A not in json.dumps(r) for r in rows)

    # Merger partial shortage reports VEST_SHORTAGE (not VEST_MISSING) & deleting source vest cascades
    with write_tx(conn):
        src_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'US0000010011', 'OLDM', 'NASDAQ', 'Old Merger Corp', 'USD', '{}')"
            ).lastrowid
        )
        src_vest = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=src_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="40",
            price="100.00",
            amount="4000.00",
            dedup_key="m-vest",
            detail={"rsu_vest_key": "G-MERG:2025-05-15"},
        )
        draft = parse_draft(
            action_kind="MERGER",
            instrument_id=src_id,
            ex_date="2025-06-01",
            ratio_num="1",
            ratio_den="1",
            new_isin="US0000010022",
            new_name="New Merged Corp",
        )
        create_action(conn, draft)
        tgt_id = int(
            conn.execute(
                "SELECT id FROM instruments WHERE isin = 'US0000010022'"
            ).fetchone()[0]
        )
        cover_over = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=tgt_id,
            event_type="SELL",
            trade_date="2025-06-02",
            quantity="45",
            price="105.00",
            amount="4725.00",
            dedup_key="m-cover-over",
            detail={"linked_vest_key": "G-MERG:2025-05-15"},
        )
    rep_m = replay_lots(load_ledger(conn, as_of=date(2025, 6, 10), basis="native"))
    ud_m = next(ud for ud in rep_m.unmatched_disposals if ud.event_id == cover_over)
    assert ud_m.units == Decimal("5")
    assert ud_m.unmatched_reason == UNMATCHED_REASON_VEST_SHORTAGE

    # Deleting source vest cascades to successor's linked cover sale!
    client = _client(cfg, conn)
    r_del_src = client.delete(f"/api/events/{src_vest}")
    assert r_del_src.status_code == 200, r_del_src.text
    assert r_del_src.json()["reversed_events"] == 2

    # Fully matched sold-out holding has NO false "missing purchase" quality_note
    r_buy_so = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Sold Out Corp",
            "ticker": "SOLD",
            "event_type": "BUY",
            "trade_date": "2025-05-15",
            "quantity": "10",
            "price": "50.00",
            "amount": "500.00",
        },
    )
    assert r_buy_so.status_code == 200, r_buy_so.text
    so_inst = r_buy_so.json()["instrument_id"]
    r_sell_so = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Sold Out Corp",
            "ticker": "SOLD",
            "existing_instrument_id": so_inst,
            "event_type": "SELL",
            "trade_date": "2025-05-16",
            "quantity": "10",
            "price": "60.00",
            "amount": "600.00",
        },
    )
    assert r_sell_so.status_code == 200, r_sell_so.text
    r_so = client.get(f"/api/holdings/{so_inst}")
    assert r_so.status_code == 200
    assert r_so.json()["holding"]["quality_note"] is None

    # Same-file CSV refuses cover dated before vest & re-import with changed employer value notes it
    header = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,currency,"
        "quantity,price,amount,fees,rsu_vest_key,linked_vest_key,employer_tax_inr_per_share\n"
    )
    bad_csv = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-16,USD,10,100,1000,0,K-BAD,,\n"
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-15,USD,4,101,404,0,,K-BAD,\n"
    ).encode()
    with pytest.raises(Exception, match="before its linked RSU vest"):
        parse_chavanni_csv(bad_csv)

    csv_v1 = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-15,USD,12,100,1200,0,K-DUP,,8500\n"
    ).encode()
    csv_v2 = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-15,USD,12,100,1200,0,K-DUP,,8600\n"
    ).encode()
    pv1 = preview_statement(conn, parse_chavanni_csv(csv_v1), _sha(csv_v1), "v1.csv")
    commit_import(conn, cfg, pv1, csv_v1)
    pv2 = preview_statement(conn, parse_chavanni_csv(csv_v2), _sha(csv_v2), "v2.csv")
    assert pv2.diff_events[0].status == "duplicate"
    assert "won't be saved" in pv2.diff_events[0].reason
    conn.close()


def test_vest_date_edits_relink_allotment_date_and_exhausted_ambiguity(tmp_path: Path) -> None:
    """Editing vest date, relinking cover sale, or vest/allotment date offset keep links intact;
    exhausting a newer duplicate-date vest never lets an undated cover fall back to an older vest."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in (
            "2025-04-15",
            "2025-05-14",
            "2025-05-15",
            "2025-05-16",
            "2025-05-20",
            "2025-05-25",
            "2025-05-26",
            "2025-05-27",
        ):
            _add_fx(conn, d, "85.00")
    client = _client(cfg, conn)

    # 1. Create vest (May 15) + cover (May 16) via API, then move vest to May 14 -> still matches!
    r_pair = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "40",
            "price": "100.00",
            "cover_sale_date": "2025-05-16",
            "cover_sale_shares": "14",
            "cover_sale_price": "102.00",
        },
    )
    assert r_pair.status_code == 200, r_pair.text
    v1_id, c1_id = r_pair.json()["event_ids"]
    r_move = client.patch(f"/api/events/{v1_id}", json={"trade_date": "2025-05-14"})
    assert r_move.status_code == 200, r_move.text
    rep1 = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep1.unmatched_disposals == []
    assert len(rep1.closed_matches) == 1 and rep1.closed_matches[0].units == Decimal("14")
    assert sum((lot.remaining_units for lot in rep1.open_lots), Decimal("0")) == Decimal("26")

    # 2. Relink cover sale to a second vest (May 15) via linked_vest_key -> succeeds & clears stale vest_date!
    r_v2 = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "30",
            "price": "105.00",
        },
    )
    assert r_v2.status_code == 200, r_v2.text
    v2_key = next(
        e.raw_detail["rsu_vest_key"]
        for e in load_ledger(conn, as_of=date(2025, 6, 1)).listed_events
        if e.id == r_v2.json()["event_id"]
    )
    r_relink = client.patch(f"/api/events/{c1_id}", json={"linked_vest_key": v2_key})
    assert r_relink.status_code == 200, r_relink.text
    assert r_relink.json()["vest_date"] is None
    rep2 = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep2.unmatched_disposals == []
    assert rep2.closed_matches[0].acq_date == date(2025, 5, 15)

    # 3. CSV vest allotted May 26 with vest_date May 25 + cover with vest_date May 25 -> matches!
    header = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,currency,"
        "quantity,price,amount,fees,rsu_vest_key,linked_vest_key,vest_date,vest_period\n"
    )
    csv_offset = (
        header
        + f"ET-2,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-26,USD,40,100,4000,0,G-OFF:2025-05-25,,2025-05-25,P1\n"
        + f"ET-2,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-27,USD,14,101,1414,0,,G-OFF:2025-05-25,2025-05-25,\n"
    ).encode()
    p_off = preview_statement(conn, parse_chavanni_csv(csv_offset), _sha(csv_offset), "offset.csv")
    c_off = commit_import(conn, cfg, p_off, csv_offset)
    assert c_off.inserted_events == 2
    rep3 = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert rep3.unmatched_disposals == []
    assert any(m.linked_vest_key == "G-OFF:2025-05-25" for m in rep3.closed_matches)

    # Changing only vest_period on re-import flags that RSU vest details won't be saved
    csv_offset_p2 = csv_offset.replace(b",P1\n", b",P2\n")
    p_off2 = preview_statement(
        conn, parse_chavanni_csv(csv_offset_p2), _sha(csv_offset_p2), "offset2.csv"
    )
    assert p_off2.diff_events[0].status == "duplicate"
    assert "won't be saved" in p_off2.diff_events[0].reason

    # 4. Exhausting a newer vest with a duplicate multi-date key STILL treats undated cover as ambiguous
    acc_id = int(conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0])
    inst_id = int(conn.execute("SELECT id FROM instruments LIMIT 1").fetchone()[0])
    with write_tx(conn):
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-04-15",
            quantity="20",
            price="50.00",
            amount="1000.00",
            dedup_key="exh-apr",
            detail={"rsu_vest_key": "K-EXH"},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="10",
            price="100.00",
            amount="1000.00",
            dedup_key="exh-may",
            detail={"rsu_vest_key": "K-EXH"},
        )
        # First cover dated with vest_date=2025-05-15 exhausts the May lot
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="10",
            price="101.00",
            amount="1010.00",
            dedup_key="exh-c1",
            detail={"linked_vest_key": "K-EXH", "vest_date": "2025-05-15"},
        )
        # Second cover has NO vest_date -> must NOT fall back to April ($50)!
        cover_exh2 = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-20",
            quantity="5",
            price="102.00",
            amount="510.00",
            dedup_key="exh-c2",
            detail={"linked_vest_key": "K-EXH"},
        )
    rep_exh = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    ud_exh = next(ud for ud in rep_exh.unmatched_disposals if ud.event_id == cover_exh2)
    assert ud_exh.unmatched_reason == UNMATCHED_REASON_VEST_AMBIGUOUS
    conn.close()


def test_cross_file_withholding_zero_cover_prices_and_multi_tranche_change_sets(
    tmp_path: Path,
) -> None:
    """Cross-file double withholding & different-date keys are refused; zero cover prices refused on
    POST/PATCH/CSV; multi-tranche & relink change sets are properly guarded and PAN-redacted."""
    from chavanni.core.ingest.models import IngestionError

    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2025-05-15", "2025-05-16", "2025-05-22", "2025-05-23"):
            _add_fx(conn, d, "85.00")
    client = _client(cfg, conn)

    header = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,currency,"
        "quantity,price,amount,fees,rsu_vest_key,linked_vest_key,vested_shares,withheld_shares\n"
    )
    # 1. Zero-priced cover sale refused in CSV, standalone POST, and PATCH
    csv_zero_cover = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-16,USD,14,0,0,0,,K-ZERO,,\n"
    ).encode()
    with pytest.raises(Exception, match="greater than zero"):
        parse_chavanni_csv(csv_zero_cover)

    assert (
        client.post(
            "/api/manual-events",
            json={
                "pan": PAN_A,
                "kind": "equity",
                "currency": "USD",
                "name": "Acme Corp",
                "isin": "US0000010001",
                "ticker": "ACME",
                "event_type": "SELL",
                "trade_date": "2025-05-16",
                "quantity": "14",
                "price": "0",
                "amount": "0",
                "linked_vest_key": "K-ZERO",
            },
        ).status_code
        == 400
    )

    # 2. Cross-file double withholding refused in BOTH orders (vest-then-cover AND cover-then-vest)
    f_wh = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-15,USD,26,100,2600,0,K-WH,,40,14\n"
    ).encode()
    f_cov = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-16,USD,14,102,1428,0,,K-WH,,\n"
    ).encode()
    p_wh = preview_statement(conn, parse_chavanni_csv(f_wh), _sha(f_wh), "wh.csv")
    commit_import(conn, cfg, p_wh, f_wh)
    with pytest.raises(IngestionError, match="withheld"):
        preview_statement(conn, parse_chavanni_csv(f_cov), _sha(f_cov), "cov.csv")

    # Reverse order (cover first, then withheld vest)
    f_cov2 = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-16,USD,14,102,1428,0,,K-WH2,,\n"
    ).encode()
    f_wh2 = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-15,USD,26,100,2600,0,K-WH2,,40,14\n"
    ).encode()
    p_c2 = preview_statement(conn, parse_chavanni_csv(f_cov2), _sha(f_cov2), "cov2.csv")
    commit_import(conn, cfg, p_c2, f_cov2)
    with pytest.raises(IngestionError, match="withheld"):
        preview_statement(conn, parse_chavanni_csv(f_wh2), _sha(f_wh2), "wh2.csv")

    # Cross-file different-date duplicate key refused
    f_dup_date = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-16,USD,10,100,1000,0,K-WH,,10,\n"
    ).encode()
    with pytest.raises(IngestionError, match="vest key"):
        preview_statement(conn, parse_chavanni_csv(f_dup_date), _sha(f_dup_date), "dupdate.csv")

    # 3. Duplicate-date POST error does NOT echo a PAN-shaped vest key
    r_pan_v1 = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-15",
            "vested_shares": "10",
            "price": "100.00",
            "rsu_vest_key": f"grant:{PAN_A}",
        },
    )
    assert r_pan_v1.status_code == 200
    r_pan_v2 = client.post(
        "/api/manual-events",
        json={
            "pan": PAN_A,
            "kind": "equity",
            "currency": "USD",
            "name": "Acme Corp",
            "isin": "US0000010001",
            "ticker": "ACME",
            "event_type": "RSU_VEST",
            "trade_date": "2025-05-16",
            "vested_shares": "10",
            "price": "100.00",
            "rsu_vest_key": f"grant:{PAN_A}",
        },
    )
    assert r_pan_v2.status_code == 400
    assert PAN_A not in r_pan_v2.text

    # 4. Multi-tranche change set: deleting BOTH vests exposes cover sale, blocks edit+delete & untick,
    #    blocks relinking a sale to a vest being deleted, and redacts PAN in linked_group_id!
    acc_id = int(conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0])
    inst_id = int(conn.execute("SELECT id FROM instruments LIMIT 1").fetchone()[0])
    with write_tx(conn):
        t1 = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="10",
            price="100.00",
            amount="1000.00",
            dedup_key="cs-t1",
            detail={"rsu_vest_key": f"tranche:{PAN_A}"},
        )
        t2 = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="20",
            price="100.00",
            amount="2000.00",
            dedup_key="cs-t2",
            detail={"rsu_vest_key": f"tranche:{PAN_A}"},
        )
        c_tr = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="15",
            price="102.00",
            amount="1530.00",
            dedup_key="cs-ct",
            detail={"linked_vest_key": f"tranche:{PAN_A}"},
        )
        plain_sell = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_id,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="2",
            price="102.00",
            amount="204.00",
            dedup_key="cs-plain",
        )

    # Zero-price PATCH on existing cover sale refused!
    assert client.patch(f"/api/events/{c_tr}", json={"price": "0", "amount": "0"}).status_code == 400

    # Edit cover + delete both tranches -> BLOCKED + linked_group_id redacted
    rec_both = enqueue_transaction_change_set(
        conn,
        producer="mcp_stdio",
        producer_label="Test",
        title="Edit cover and delete both tranches",
        changes=[
            {
                "op": "transaction_edit",
                "event_id": c_tr,
                "expected": {
                    "event_type": "SELL",
                    "trade_date": "2025-05-16",
                    "quantity": "15",
                    "price": "102.00",
                    "amount": "1530.00",
                    "fees": "0",
                },
                "changes": {"fees": "1.00"},
            },
            {
                "op": "transaction_delete",
                "event_id": t1,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "10",
                    "price": "100.00",
                    "amount": "1000.00",
                    "fees": "0",
                },
            },
            {
                "op": "transaction_delete",
                "event_id": t2,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "20",
                    "price": "100.00",
                    "amount": "2000.00",
                    "fees": "0",
                },
            },
        ],
    )
    item_both = int(
        conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?", (rec_both.submission_id,)
        ).fetchone()[0]
    )
    prev_both = preview_review_item(conn, cfg, item_both)
    assert prev_both["change_set_preview"]["can_apply"] is False
    assert prev_both["change_set_preview"]["blocking_errors"]
    assert PAN_A not in json.dumps(prev_both["change_set_preview"])
    # Both vest delete ops show c_tr in linked_event_ids!
    vest_ops = [
        o for o in prev_both["change_set_preview"]["operations"] if o["op"] == "transaction_delete"
    ]
    assert all(c_tr in o["linked_event_ids"] for o in vest_ops)

    # Relinking plain_sell to tranche vest while deleting both tranches -> BLOCKED!
    rec_relink = enqueue_transaction_change_set(
        conn,
        producer="mcp_stdio",
        producer_label="Test",
        title="Relink sale to deleted vest",
        changes=[
            {
                "op": "transaction_edit",
                "event_id": plain_sell,
                "expected": {
                    "event_type": "SELL",
                    "trade_date": "2025-05-16",
                    "quantity": "2",
                    "price": "102.00",
                    "amount": "204.00",
                    "fees": "0",
                },
                "changes": {"linked_vest_key": f"tranche:{PAN_A}"},
            },
            {
                "op": "transaction_delete",
                "event_id": t1,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "10",
                    "price": "100.00",
                    "amount": "1000.00",
                    "fees": "0",
                },
            },
            {
                "op": "transaction_delete",
                "event_id": t2,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "20",
                    "price": "100.00",
                    "amount": "2000.00",
                    "fees": "0",
                },
            },
        ],
    )
    item_relink = int(
        conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?",
            (rec_relink.submission_id,),
        ).fetchone()[0]
    )
    prev_relink = preview_review_item(conn, cfg, item_relink)
    assert prev_relink["change_set_preview"]["can_apply"] is False
    assert any("link transaction" in e.lower() for e in prev_relink["change_set_preview"]["blocking_errors"])

    # 5. Two pre-generated previews for withheld vest + linked cover: second commit MUST be refused
    #    in BOTH orders (vest-then-cover AND cover-then-vest)!
    f_conc_wh = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-22,USD,26,100,2600,0,K-CONC,,40,14\n"
    ).encode()
    f_conc_cov = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-23,USD,14,102,1428,0,,K-CONC,,\n"
    ).encode()
    p_c_wh = preview_statement(conn, parse_chavanni_csv(f_conc_wh), _sha(f_conc_wh), "c_wh.csv")
    p_c_cov = preview_statement(conn, parse_chavanni_csv(f_conc_cov), _sha(f_conc_cov), "c_cov.csv")
    assert p_c_wh.diff_events[0].status == "new"
    assert p_c_cov.diff_events[0].status == "new"
    c_wh_res = commit_import(conn, cfg, p_c_wh, f_conc_wh)
    assert c_wh_res.inserted_events == 1
    with pytest.raises(IngestionError, match="withheld"):
        commit_import(conn, cfg, p_c_cov, f_conc_cov)

    # Reverse concurrent order: cover committed first, withheld vest committed second -> refused!
    with write_tx(conn):
        for d in ("2025-05-24", "2025-05-25"):
            _add_fx(conn, d, "85.00")
    f_rev_cov = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,SELL,2025-05-25,USD,14,102,1428,0,,K-CONC-REV,,\n"
    ).encode()
    f_rev_wh = (
        header
        + f"ET-1,{PAN_A},E*TRADE,equity,US0000010001,ACME,Acme Corp,RSU_VEST,2025-05-24,USD,26,100,2600,0,K-CONC-REV,,40,14\n"
    ).encode()
    p_r_cov = preview_statement(conn, parse_chavanni_csv(f_rev_cov), _sha(f_rev_cov), "r_cov.csv")
    p_r_wh = preview_statement(conn, parse_chavanni_csv(f_rev_wh), _sha(f_rev_wh), "r_wh.csv")
    assert p_r_cov.diff_events[0].status == "new"
    assert p_r_wh.diff_events[0].status == "new"
    assert commit_import(conn, cfg, p_r_cov, f_rev_cov).inserted_events == 1
    with pytest.raises(IngestionError, match="withheld"):
        commit_import(conn, cfg, p_r_wh, f_rev_wh)

    # Two owners sharing an instrument and vest key on different dates never pollute each other's ambiguity!
    pan_b = "FGHIJ5678K"
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Spouse', 0, '2025-01-01')",
            (pan_b,),
        )
        acc_b = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
                "VALUES ('broker', 'E*TRADE', 'ET-B2', ?, 'active', '2025-01-01')",
                (pan_b,),
            ).lastrowid
        )
        inst_iso = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'US0000010066', 'ISOX', 'NASDAQ', 'Iso Corp', 'USD', '{}')"
            ).lastrowid
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_iso,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="20",
            price="100.00",
            amount="2000.00",
            dedup_key="iso-a-v",
            detail={"rsu_vest_key": "K-SHARED"},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_iso,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="7",
            price="101.00",
            amount="707.00",
            dedup_key="iso-a-c",
            detail={"linked_vest_key": "K-SHARED"},
        )
        _insert_ev(
            conn,
            acc_id=acc_b,
            inst_id=inst_iso,
            event_type="RSU_VEST",
            trade_date="2025-05-22",
            quantity="20",
            price="110.00",
            amount="2200.00",
            dedup_key="iso-b-v",
            detail={"rsu_vest_key": "K-SHARED"},
        )
        _insert_ev(
            conn,
            acc_id=acc_b,
            inst_id=inst_iso,
            event_type="SELL",
            trade_date="2025-05-23",
            quantity="7",
            price="111.00",
            amount="777.00",
            dedup_key="iso-b-c",
            detail={"linked_vest_key": "K-SHARED"},
        )
    rep_iso = replay_lots(load_ledger(conn, as_of=date(2025, 6, 1), basis="native"))
    assert [ud for ud in rep_iso.unmatched_disposals if ud.instrument_id == inst_iso] == []

    # 6. Deleting instrument A's vest does NOT block relinking instrument B's sale with the same key!
    with write_tx(conn):
        inst_b = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'US0000010088', 'OTHR', 'NASDAQ', 'Other Corp', 'USD', '{}')"
            ).lastrowid
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_b,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="10",
            price="50.00",
            amount="500.00",
            dedup_key="instb-vest",
            detail={"rsu_vest_key": f"tranche:{PAN_A}"},
        )
        sell_b = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=inst_b,
            event_type="SELL",
            trade_date="2025-05-16",
            quantity="3",
            price="52.00",
            amount="156.00",
            dedup_key="instb-sell",
        )
    rec_cross_inst = enqueue_transaction_change_set(
        conn,
        producer="mcp_stdio",
        producer_label="Test",
        title="Relink B sale while deleting A vests",
        changes=[
            {
                "op": "transaction_edit",
                "event_id": sell_b,
                "expected": {
                    "event_type": "SELL",
                    "trade_date": "2025-05-16",
                    "quantity": "3",
                    "price": "52.00",
                    "amount": "156.00",
                    "fees": "0",
                },
                "changes": {"linked_vest_key": f"tranche:{PAN_A}"},
            },
            {
                "op": "transaction_delete",
                "event_id": t1,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "10",
                    "price": "100.00",
                    "amount": "1000.00",
                    "fees": "0",
                },
            },
            {
                "op": "transaction_delete",
                "event_id": t2,
                "expected": {
                    "event_type": "RSU_VEST",
                    "trade_date": "2025-05-15",
                    "quantity": "20",
                    "price": "100.00",
                    "amount": "2000.00",
                    "fees": "0",
                },
            },
        ],
    )
    item_ci = int(
        conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?",
            (rec_cross_inst.submission_id,),
        ).fetchone()[0]
    )
    prev_ci = preview_review_item(conn, cfg, item_ci)
    assert prev_ci["change_set_preview"]["can_apply"] is True
    assert not prev_ci["change_set_preview"]["blocking_errors"]

    # 7. After a 1:1 merger, exhausting May's carried vest still marks undated cover as ambiguous
    with write_tx(conn):
        for d in ("2025-04-15", "2025-05-15", "2025-06-01", "2025-06-02", "2025-06-03"):
            _add_fx(conn, d, "85.00")
        m_src = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'US0000010077', 'MSRC', 'NASDAQ', 'Merge Src Corp', 'USD', '{}')"
            ).lastrowid
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=m_src,
            event_type="RSU_VEST",
            trade_date="2025-04-15",
            quantity="20",
            price="50.00",
            amount="1000.00",
            dedup_key="mamb-apr",
            detail={"rsu_vest_key": "K-MAMB"},
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=m_src,
            event_type="RSU_VEST",
            trade_date="2025-05-15",
            quantity="10",
            price="100.00",
            amount="1000.00",
            dedup_key="mamb-may",
            detail={"rsu_vest_key": "K-MAMB"},
        )
        create_action(
            conn,
            parse_draft(
                action_kind="MERGER",
                instrument_id=m_src,
                ex_date="2025-06-01",
                ratio_num="1",
                ratio_den="1",
                new_isin="US0000010099",
                new_name="Merge Tgt Corp",
            ),
        )
        m_tgt = int(
            conn.execute("SELECT id FROM instruments WHERE isin = 'US0000010099'").fetchone()[0]
        )
        _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=m_tgt,
            event_type="SELL",
            trade_date="2025-06-02",
            quantity="10",
            price="105.00",
            amount="1050.00",
            dedup_key="mamb-c1",
            detail={"linked_vest_key": "K-MAMB", "vest_date": "2025-05-15"},
        )
        c_mamb2 = _insert_ev(
            conn,
            acc_id=acc_id,
            inst_id=m_tgt,
            event_type="SELL",
            trade_date="2025-06-03",
            quantity="5",
            price="106.00",
            amount="530.00",
            dedup_key="mamb-c2",
            detail={"linked_vest_key": "K-MAMB"},
        )
    rep_mamb = replay_lots(load_ledger(conn, as_of=date(2025, 6, 10), basis="native"))
    ud_mamb = next(ud for ud in rep_mamb.unmatched_disposals if ud.event_id == c_mamb2)
    assert ud_mamb.unmatched_reason == UNMATCHED_REASON_VEST_AMBIGUOUS
    conn.close()


# A vest of 10 with 3 withheld (7 received), or a vest of 7 with none withheld.
_CLEARED_VEST_FIELDS = {
    "withheld": ("3", {"withheld_shares": ""}, "withheld_shares (0)"),
    "withheld_and_quantity_to_vested": (
        "3",
        {"withheld_shares": "", "quantity": "10", "amount": "1000"},
        ("10", "10", None),
    ),
    "withheld_and_vested_to_quantity": (
        "3",
        {"withheld_shares": "", "vested_shares": "7"},
        ("7", "7", None),
    ),
    "vested_while_withheld_stays": ("3", {"vested_shares": ""}, "Clear withheld_shares too"),
    "vested_and_quantity_while_withheld_stays": (
        "3",
        {"vested_shares": "", "quantity": "8", "amount": "800"},
        "Clear withheld_shares too",
    ),
    "both": ("3", {"vested_shares": "", "withheld_shares": ""}, ("7", None, None)),
    "both_and_quantity": (
        "3",
        {"vested_shares": "", "withheld_shares": "", "quantity": "8", "amount": "800"},
        ("8", None, None),
    ),
    "vested_and_zero_withheld": (
        "3",
        {"vested_shares": "", "withheld_shares": "0"},
        ("7", None, None),
    ),
    "vested_with_none_withheld": (None, {"vested_shares": ""}, ("7", None, None)),
    "vested_and_quantity_with_none_withheld": (
        None,
        {"vested_shares": "", "quantity": "8", "amount": "800"},
        ("8", None, None),
    ),
}


@pytest.mark.parametrize("through", ["web", "mcp"])
@pytest.mark.parametrize("case", _CLEARED_VEST_FIELDS)
def test_clearing_vest_share_fields_never_changes_another_figure_by_itself(
    tmp_path: Path, case: str, through: str
) -> None:
    withheld, changes, outcome = _CLEARED_VEST_FIELDS[case]
    cfg, conn = _make_env(tmp_path)
    client = _client(cfg, conn)
    vest = {
        "pan": PAN_A,
        "kind": "equity",
        "currency": "USD",
        "name": "Acme Corp",
        "ticker": "ACME",
        "event_type": "RSU_VEST",
        "trade_date": "2025-05-15",
        "quantity": "7",
        "vested_shares": "10" if withheld else "7",
        "price": "100.00",
        "amount": "700.00",
    }
    if withheld:
        vest["withheld_shares"] = withheld
    created = client.post("/api/manual-events", json=vest)
    assert created.status_code == 200, created.text
    event_id = created.json()["event_id"]

    def stored_rows() -> int:
        return conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]

    def active_vest():
        return next(
            e for e in load_ledger(conn).listed_events if e.event_type == "RSU_VEST"
        )

    before = (stored_rows(), active_vest().id, active_vest().detail)
    refusal = outcome if isinstance(outcome, str) else None

    if through == "web":
        res = client.patch(f"/api/events/{event_id}", json=changes)
        if refusal:
            assert res.status_code == 400, res.text
            assert refusal in res.json()["detail"]
        else:
            assert res.status_code == 200, res.text
    else:
        row = mcp_call(cfg, "list_events", {})["rows"][0]
        expected = {
            k: row.get(f"exact_{k}", row.get(k))
            for k in ("event_type", "trade_date", "quantity", "price", "amount", "fees")
        }
        receipt = mcp_call(
            cfg,
            "propose_transaction_changes",
            {
                "changes": [
                    {
                        "op": "transaction_edit",
                        "event_id": event_id,
                        "expected": expected,
                        "changes": changes,
                    }
                ]
            },
        )
        item_id = conn.execute(
            "SELECT review_item_id FROM review_submissions WHERE id = ?",
            (receipt["submission_id"],),
        ).fetchone()[0]
        preview = preview_review_item(conn, cfg, item_id)
        blocking = preview["change_set_preview"]["blocking_errors"]

        def approve() -> None:
            approve_review_item(conn, cfg, item_id, preview_revision=preview["preview_revision"])

        if refusal:
            assert any(refusal in message for message in blocking), blocking
            with pytest.raises(ValueError):
                approve()
        else:
            assert not blocking
            approve()

    if refusal:
        assert (stored_rows(), active_vest().id, active_vest().detail) == before
        return
    assert isinstance(outcome, tuple)
    quantity, vested, left_withheld = outcome
    saved = active_vest()
    assert saved.quantity == Decimal(quantity)
    assert saved.detail.get("vested_shares") == vested
    assert saved.detail.get("withheld_shares") == left_withheld


_VEST_FILE_FAULTS = {
    # (rows before the faulty one, the faulty row, field, message)
    "one_key_on_two_dates": (
        [("RSU_VEST", "2024-02-10", "10", "K1", "", "")],
        ("RSU_VEST", "2024-03-10", "10", "K1", "", ""),
        "rsu_vest_key",
        "multiple dates",
    ),
    "cover_sale_before_its_vest": (
        [("RSU_VEST", "2024-02-10", "10", "K1", "", "")],
        ("SELL", "2024-02-01", "3", "", "K1", ""),
        "linked_vest_key",
        "cannot be before",
    ),
    "cover_sale_of_a_vest_with_withheld_shares": (
        [("RSU_VEST", "2024-02-10", "7", "K1", "", "3")],
        ("SELL", "2024-02-11", "3", "", "K1", ""),
        "linked_vest_key",
        "already has withheld_shares",
    ),
}


@pytest.mark.parametrize("blank_row", [False, True], ids=["no_blank", "after_blank_row"])
@pytest.mark.parametrize("case", _VEST_FILE_FAULTS)
def test_vest_and_cover_sale_errors_name_the_faulty_row(case: str, blank_row: bool) -> None:
    earlier, faulty, field, message = _VEST_FILE_FAULTS[case]
    names = ("event_type", "trade_date", "quantity", "rsu_vest_key", "linked_vest_key", "withheld_shares")
    rows: list[dict[str, str]] = []
    for values in [("BUY", "2024-01-02", "1", "", "", ""), *earlier, faulty]:
        row = dict(zip(names, values, strict=True))
        rows.append(
            {
                "account": "ET-1",
                "institution": "E*TRADE",
                "pan": PAN_A,
                "kind": "equity",
                "ticker": "ACME",
                "name": "Acme Corp",
                "currency": "USD",
                "price": "100",
                "amount": str(int(row["quantity"]) * 100),
                **row,
            }
        )
    if blank_row:
        rows.insert(1, {})
    header = list(rows[-1])
    csv_text = "".join(
        ",".join(cells) + "\n"
        for cells in [header, *([row.get(key, "") for key in header] for row in rows)]
    )

    # The faulty row is last; the header is line 1.
    with pytest.raises(Exception, match=message) as from_csv:
        parse_chavanni_csv(csv_text.encode())
    assert f"line {len(rows) + 1}:" in str(from_csv.value)

    with pytest.raises(Exception, match=message) as from_statement:
        parse_standard_statement_dict({"format": "statement-v1", "events": rows})
    assert f"events[{len(rows) - 1}].{field}" in str(from_statement.value)
