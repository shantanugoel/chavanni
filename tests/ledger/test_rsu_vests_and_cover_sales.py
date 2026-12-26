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
    UNMATCHED_REASON_VEST_MISSING,
    UNMATCHED_REASON_VEST_SHORTAGE,
)
from chavanni.core.seed_demo import add_sample_examples, refresh_sample_us_data, seed_demo_data
from chavanni.core.tax.gains import realized_gains
from chavanni.mcp.server import TokenScope, create_ext_read_service
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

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
        for d in ("2025-05-15", "2025-05-16"):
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
