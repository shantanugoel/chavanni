"""Issue #16: same-day buys and sells in one account are speculative, not capital gains.

All PANs, names, accounts and statements here are made up.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.returns import portfolio_cashflows, xirr_for_instrument
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import (
    compute_holdings,
    load_ledger,
    replay_checkpoints,
    replay_lots,
)
from chavanni.core.ledger.models import (
    ONE,
    ZERO,
    Account,
    Instrument,
    Ledger,
    LedgerEvent,
    OpenLot,
)
from chavanni.core.pans import pan_ids
from chavanni.core.seed_demo import seed_demo_data
from chavanni.core.tax.gains import export_schedule_112a_csv, realized_gains, tax_harvesting
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "QQQQQ1111Q"
OTHER_PAN = "WWWWW1234W"
FY = "2026-27"
MONEY = Decimal("0.01")

_dedup = 0


def _key() -> str:
    global _dedup
    _dedup += 1
    return f"intraday-{_dedup}"


def _db(tmp_path: Path, pan: str = PAN) -> tuple[Any, int]:
    path = tmp_path / "intraday.db"
    migrate(path)
    conn = connect_rw(path)
    with write_tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2025-01-01')",
            (pan,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES ('demat', 'TestBroker', 'TB-1', ?, '2025-01-01')",
            (pan,),
        ).lastrowid
    return conn, int(acc)


def _account(conn: Any, pan: str = PAN, external_id: str = "TB-2", kind: str = "demat", institution: str = "TestBroker") -> int:
    with write_tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2025-01-01')",
            (pan,),
        )
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES (?, ?, ?, ?, '2025-01-01')",
                (kind, institution, external_id, pan),
            ).lastrowid
        )


def _instrument(
    conn: Any,
    *,
    kind: str = "equity",
    name: str = "Test Equity Ltd",
    isin: str | None = None,
    basis: str = "equity_oriented",
    category: str | None = None,
) -> int:
    with write_tx(conn):
        inst = conn.execute(
            "INSERT INTO instruments (kind, isin, name, category) VALUES (?, ?, ?, ?)",
            (kind, isin, name, category),
        ).lastrowid
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) VALUES (?, '1990-01-01', ?, 'test')",
            (inst, basis),
        )
    return int(inst)


def add_event(
    conn: Any,
    acc: int,
    inst: int,
    event_type: str,
    day: date,
    qty: str,
    price: str,
    amount: str,
    *,
    fees: str = "0",
    stt: str = "0",
    exec_time: str | None = None,
    detail: dict[str, Any] | None = None,
) -> int:
    d = dict(detail or {})
    if stt != "0":
        d["stt"] = stt
    if exec_time is not None:
        d["order_execution_time"] = exec_time
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                    source_kind, dedup_key, occurrence_index, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, 0, ?, '2026-01-01')
                """,
                (
                    event_type,
                    acc,
                    inst,
                    day.isoformat(),
                    qty,
                    price,
                    amount,
                    fees,
                    _key(),
                    json.dumps(d),
                ),
            ).lastrowid
        )


def _gain_by_id(conn: Any, pan: str = PAN, fy: str = "2025-26"):
    return realized_gains(load_ledger(conn, as_of=date(2026, 3, 31)), fy, pan)


def _spec(row):
    return (
        row.buy_event_id,
        row.sell_event_id,
        row.account_label,
        row.units,
        row.buy_amount,
        row.buy_fees,
        row.buy_stt,
        row.sale_amount,
        row.sale_fees,
        row.sale_stt,
        row.gain,
    )


# --------------------------------------------------------------------------------------
# The issue example and basic buy/sell ordering
# --------------------------------------------------------------------------------------


def test_issue_example_same_day_trades_are_speculative_and_old_lot_is_untouched(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01011", name="Old Lot Ltd")
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "50", "500", "25000", exec_time="09:15:00")
    add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "50", "505", "25250", exec_time="15:20:00")

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.rows == []
    assert rep.stcg_111a_gain == ZERO and rep.ltcg_112a_gain == ZERO
    assert rep.stcg_slab_gain == ZERO and rep.ltcg_112_gain == ZERO
    assert rep.estimated_stcg_111a_tax == ZERO
    assert rep.estimated_ltcg_112a_tax == ZERO
    assert rep.estimated_ltcg_112_tax == ZERO
    assert rep.ltcg_112a_headroom == rep.ltcg_112a_exemption_limit == Decimal("125000.00")
    assert len(rep.speculative_rows) == 1
    sr = rep.speculative_rows[0]
    assert sr.units == Decimal("50")
    assert sr.buy_amount == Decimal("25000.00") and sr.sale_amount == Decimal("25250.00")
    assert sr.gain == Decimal("250.00")
    assert rep.speculative_gain == Decimal("250.00")
    assert "Test Equity" not in export_schedule_112a_csv(rep)
    assert "Old Lot Ltd" not in export_schedule_112a_csv(rep)

    replay = replay_lots(ledger)
    lots = [lot for lot in replay.open_lots if lot.instrument_id == inst]
    assert len(lots) == 1
    lot = lots[0]
    assert lot.acq_date == date(2020, 5, 1)
    assert lot.remaining_units == Decimal("100")
    assert lot.remaining_cost == Decimal("40000")

    conn.close()


@pytest.mark.parametrize("sell_first", [False, True])
def test_buy_then_sell_and_sell_then_buy_match_the_same(tmp_path: Path, sell_first: bool) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01012")
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    buy_time, sell_time = ("14:00:00", "09:15:00") if sell_first else ("09:15:00", "14:00:00")
    add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "20", "500", "10000", exec_time=buy_time)
    add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "20", "510", "10200", exec_time=sell_time)

    rep = _gain_by_id(conn)
    assert rep.rows == []
    assert len(rep.speculative_rows) == 1
    assert rep.speculative_rows[0].units == Decimal("20")
    assert rep.speculative_gain == Decimal("200.00")
    replay = replay_lots(load_ledger(conn, as_of=date(2026, 3, 31)))
    (lot,) = [lot for lot in replay.open_lots if lot.instrument_id == inst]
    assert lot.remaining_units == Decimal("100") and lot.remaining_cost == Decimal("40000")
    conn.close()


@pytest.mark.parametrize(
    ("day_buy", "day_sell"),
    [("80", "30"), ("30", "80")],
)
@pytest.mark.parametrize("sell_first", [False, True])
def test_unequal_quantities_net_remainder_goes_through_fifo(
    tmp_path: Path, day_buy: str, day_sell: str, sell_first: bool
) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01013")
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    buy_time, sell_time = ("14:00:00", "09:15:00") if sell_first else ("09:15:00", "14:00:00")
    add_event(conn, acc, inst, "BUY", date(2025, 6, 10), day_buy, "500", str(Decimal(day_buy) * 500), exec_time=buy_time)
    add_event(conn, acc, inst, "SELL", date(2025, 6, 10), day_sell, "510", str(Decimal(day_sell) * 510), exec_time=sell_time)

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    matched = min(Decimal(day_buy), Decimal(day_sell))
    assert len(rep.speculative_rows) == 1
    assert rep.speculative_rows[0].units == matched
    assert rep.speculative_gain == matched * Decimal("10")

    replay = replay_lots(ledger)
    lots = sorted((lot for lot in replay.open_lots if lot.instrument_id == inst), key=lambda lot: lot.acq_date)
    if Decimal(day_buy) > Decimal(day_sell):
        # Net buy: the old 2020 lot is untouched and a new lot dated that day is created.
        net = Decimal(day_buy) - Decimal(day_sell)
        assert rep.rows == []
        assert len(lots) == 2
        assert lots[0].acq_date == date(2020, 5, 1) and lots[0].remaining_units == Decimal("100")
        assert lots[1].acq_date == date(2025, 6, 10) and lots[1].remaining_units == net
        assert lots[1].remaining_cost == net * Decimal("500")
    else:
        # Net sell: all buys matched, and the remaining sell consumes the oldest lot.
        net = Decimal(day_sell) - Decimal(day_buy)
        assert len(replay.closed_matches) == 1
        assert replay.closed_matches[0].units == net
        assert replay.closed_matches[0].acq_date == date(2020, 5, 1)
        assert len(lots) == 1 and lots[0].acq_date == date(2020, 5, 1)
        assert lots[0].remaining_units == Decimal("100") - net
        assert rep.rows[0].units == net and rep.rows[0].section == "112A"
    conn.close()


def test_several_fills_each_side_use_execution_time_then_position(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01014")
    # Buys: 10 @09:15, 20 @10:00. Sells: 15 @11:00, 10 @14:00. Total buy 30, sell 25.
    b1 = add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "10", "100", "1000", fees="1", exec_time="09:15:00")
    b2 = add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "20", "110", "2200", fees="2", exec_time="10:00:00")
    s1 = add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "15", "120", "1800", fees="3", exec_time="11:00:00")
    s2 = add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "10", "130", "1300", fees="4", exec_time="14:00:00")

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.rows == []
    # Buy fills are matched earliest first: b1 (10) fully, b2 15 units. Net 5 from b2 becomes the lot.
    assert [(r.buy_event_id, r.sell_event_id, r.units) for r in rep.speculative_rows] == [
        (b1, s1, Decimal("10")),
        (b2, s1, Decimal("5")),
        (b2, s2, Decimal("10")),
    ]
    assert rep.speculative_gain == Decimal("440.50")
    (new_lot,) = [lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == inst]
    assert new_lot.lot_id == b2
    assert new_lot.remaining_units == Decimal("5")
    # b2 fees 2.00 split over 20 units into slices 5, 10, 5 (intraday 5, intraday 10, delivered 5).
    # The first slices are rounded and the last (delivered) slice takes the remainder.
    assert new_lot.remaining_fees == Decimal("0.50")
    # All sell proceeds/fees/stt are in the speculative rows.
    assert sum(r.sale_amount for r in rep.speculative_rows) == Decimal("3100.00")
    assert sum(r.sale_fees for r in rep.speculative_rows) == Decimal("7.00")
    conn.close()


# --------------------------------------------------------------------------------------
# Accounts, instrument kinds, fees and STT
# --------------------------------------------------------------------------------------


def test_same_stock_in_two_accounts_is_never_netted(tmp_path: Path) -> None:
    conn, acc_a = _db(tmp_path)
    acc_b = _account(conn, external_id="TB-2")
    inst = _instrument(conn, isin="INE111A01015")
    add_event(conn, acc_a, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    # Same day: account A sells 50, account B buys 50. No cross-account intraday match.
    add_event(conn, acc_a, inst, "SELL", date(2025, 6, 10), "50", "510", "25500", exec_time="09:15:00")
    add_event(conn, acc_b, inst, "BUY", date(2025, 6, 10), "50", "500", "25000", exec_time="09:20:00")

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.speculative_rows == [] and rep.speculative_gain == ZERO
    assert len(rep.rows) == 1 and rep.rows[0].units == Decimal("50")
    assert rep.rows[0].sale_consideration == Decimal("25500.00")
    lots = sorted(
        (lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == inst),
        key=lambda lot: lot.acq_date,
    )
    assert [(lot.account_id, lot.acq_date, lot.remaining_units) for lot in lots] == [
        (acc_a, date(2020, 5, 1), Decimal("50")),
        (acc_b, date(2025, 6, 10), Decimal("50")),
    ]

    # Both accounts having their own same-day round trip gives one speculative row per account,
    # still without netting across accounts.
    a_buy = add_event(conn, acc_a, inst, "BUY", date(2025, 6, 11), "5", "600", "3000", exec_time="09:15:00")
    a_sell = add_event(conn, acc_a, inst, "SELL", date(2025, 6, 11), "5", "610", "3050", exec_time="10:15:00")
    b_buy = add_event(conn, acc_b, inst, "BUY", date(2025, 6, 11), "7", "600", "4200", exec_time="09:15:00")
    b_sell = add_event(conn, acc_b, inst, "SELL", date(2025, 6, 11), "7", "610", "4270", exec_time="10:15:00")
    rep2 = _gain_by_id(conn)
    assert sorted((r.buy_event_id, r.sell_event_id, r.units) for r in rep2.speculative_rows) == sorted([
        (a_buy, a_sell, Decimal("5")),
        (b_buy, b_sell, Decimal("7")),
    ])
    assert rep2.speculative_gain == Decimal("120.00")
    conn.close()


def test_mutual_fund_and_sgb_same_day_trades_stay_on_plain_fifo(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    mf = _instrument(conn, kind="mutual_fund", isin="INF111A01016", name="Test Equity Fund")
    sgb = _instrument(conn, kind="sgb", isin="IN00202501016", name="Test SGB", basis="other")
    for inst, old_amount in ((mf, "100000"), (sgb, "10000")):
        add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", str(Decimal(old_amount) / 100), old_amount)
        add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "50", "1000", "50000", exec_time="09:15:00")
        add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "50", "1200", "60000", exec_time="14:00:00")

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.speculative_rows == [] and rep.speculative_gain == ZERO
    assert len(rep.rows) == 2
    assert all(row.acq_date == date(2020, 5, 1) and row.units == Decimal("50") for row in rep.rows)
    replay = replay_lots(ledger)
    for inst in (mf, sgb):
        lots = sorted((lot for lot in replay.open_lots if lot.instrument_id == inst), key=lambda lot: lot.acq_date)
        assert [(lot.acq_date, lot.remaining_units) for lot in lots] == [
            (date(2020, 5, 1), Decimal("50")),
            (date(2025, 6, 10), Decimal("50")),
        ]
    conn.close()


def test_etf_by_effective_kind_matches_same_day(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    etf = _instrument(conn, kind="etf", isin="INF204KB1799", name="Test Nifty ETF")
    add_event(conn, acc, etf, "BUY", date(2025, 6, 10), "10", "200", "2000", exec_time="09:15:00")
    add_event(conn, acc, etf, "SELL", date(2025, 6, 10), "10", "210", "2100", exec_time="14:00:00")
    rep = _gain_by_id(conn)
    assert rep.rows == []
    assert len(rep.speculative_rows) == 1 and rep.speculative_gain == Decimal("100.00")
    conn.close()


def test_etf_under_mutual_fund_kind_matches_by_effective_kind(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    etf = _instrument(conn, kind="mutual_fund", isin="INF204KB1798", name="Test Gold ETF", basis="other")
    add_event(conn, acc, etf, "BUY", date(2025, 6, 10), "10", "200", "2000", exec_time="09:15:00")
    add_event(conn, acc, etf, "SELL", date(2025, 6, 10), "10", "210", "2100", exec_time="14:00:00")
    rep = _gain_by_id(conn)
    assert rep.rows == []
    assert len(rep.speculative_rows) == 1 and rep.speculative_gain == Decimal("100.00")
    conn.close()


def test_fees_and_stt_split_without_losing_a_paise(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01017")
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    # Buy 3 units split 1 intraday / 2 delivered with fees 10.00 and STT 3.00.
    buy_id = add_event(
        conn, acc, inst, "BUY", date(2025, 6, 10), "3", "100", "300",
        fees="10.00", stt="3.00", exec_time="09:15:00",
    )
    sell_id = add_event(
        conn, acc, inst, "SELL", date(2025, 6, 10), "1", "150", "150",
        fees="10.00", stt="3.00", exec_time="14:00:00",
    )
    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    (sr,) = rep.speculative_rows
    assert (sr.buy_event_id, sr.sell_event_id, sr.units) == (buy_id, sell_id, Decimal("1"))
    # First 1/3 slice is rounded to paise; the delivered remainder (last slice) gets the rest.
    assert sr.buy_amount == Decimal("100.00")
    assert sr.buy_fees == Decimal("3.33")
    assert sr.buy_stt == Decimal("1.00")
    assert sr.gain == Decimal("150.00") - Decimal("10.00") - Decimal("100.00") - Decimal("3.33")
    lot = next(lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == inst and lot.acq_date == date(2025, 6, 10))
    assert lot.remaining_units == Decimal("2")
    assert lot.remaining_cost == Decimal("200.00")
    assert lot.remaining_fees == Decimal("6.67")
    assert sr.buy_amount + lot.remaining_cost == Decimal("300.00")
    assert sr.buy_fees + lot.remaining_fees == Decimal("10.00")

    # Now split a SELL fill 1 intraday / 2 delivered. The delivered FIFO slice must get the last
    # (remainder) portion of proceeds, fees and STT, and the sums must match the fill exactly.
    inst2 = _instrument(conn, isin="INE111A01018")
    add_event(conn, acc, inst2, "BUY", date(2020, 5, 1), "100", "400", "40000")
    add_event(conn, acc, inst2, "BUY", date(2025, 6, 10), "1", "500", "500", exec_time="09:15:00")
    add_event(
        conn, acc, inst2, "SELL", date(2025, 6, 10), "3", "300", "900",
        fees="10.00", stt="3.00", exec_time="14:00:00",
    )
    ledger2 = load_ledger(conn, as_of=date(2026, 3, 31))
    rep2 = realized_gains(ledger2, "2025-26", PAN)
    spec2 = [r for r in rep2.speculative_rows if r.instrument_id == inst2]
    assert len(spec2) == 1
    assert spec2[0].sale_amount == Decimal("300.00")
    assert spec2[0].sale_fees == Decimal("3.33")
    assert spec2[0].sale_stt == Decimal("1.00")
    (fifo,) = [r for r in rep2.rows if r.instrument_id == inst2]
    assert fifo.sale_consideration == Decimal("600.00")
    assert fifo.transfer_expenses == Decimal("6.67")
    assert fifo.stt == Decimal("2.00")
    assert spec2[0].sale_amount + fifo.sale_consideration == Decimal("900.00")
    assert spec2[0].sale_fees + fifo.transfer_expenses == Decimal("10.00")
    assert spec2[0].sale_stt + fifo.stt == Decimal("3.00")

    # A fill split into three intraday slices: 10.00 fees -> 3.33, 3.33, 3.34 (remainder last).
    inst3 = _instrument(conn, isin="INE111A01019")
    add_event(
        conn, acc, inst3, "BUY", date(2025, 6, 10), "3", "100", "300",
        fees="10.00", exec_time="09:15:00",
    )
    add_event(conn, acc, inst3, "SELL", date(2025, 6, 10), "1", "110", "110", exec_time="10:00:00")
    add_event(conn, acc, inst3, "SELL", date(2025, 6, 10), "1", "120", "120", exec_time="11:00:00")
    add_event(conn, acc, inst3, "SELL", date(2025, 6, 10), "1", "130", "130", exec_time="12:00:00")
    ledger3 = load_ledger(conn, as_of=date(2026, 3, 31))
    rep3 = realized_gains(ledger3, "2025-26", PAN)
    fees3 = [r.buy_fees for r in rep3.speculative_rows if r.instrument_id == inst3]
    assert fees3 == [Decimal("3.33"), Decimal("3.33"), Decimal("3.34")]
    assert sum(fees3) == Decimal("10.00")
    conn.close()


def test_speculative_loss_does_not_reduce_capital_gains_or_headroom(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01020")
    # Long-term gain of 500 from the 2020 lot (sold on a different day).
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "10", "100", "1000")
    add_event(conn, acc, inst, "SELL", date(2025, 6, 9), "10", "150", "1500")
    # Same-day round trip at a loss of 250.
    add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "5", "200", "1000", exec_time="09:15:00")
    add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "5", "150", "750", exec_time="14:00:00")

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.ltcg_112a_gain == Decimal("500.00")
    assert rep.speculative_gain == Decimal("-250.00")
    assert rep.ltcg_112a_headroom == Decimal("124500.00")
    harvest = tax_harvesting(ledger, "2025-26", PAN)
    assert harvest.ltcg_112a_realized == Decimal("500.00")
    assert harvest.ltcg_112a_headroom == Decimal("124500.00")
    conn.close()


def test_intraday_with_depository_settlement_and_pooling(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01024")
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    # Same day broker buy 100 (fees 10) / sell 40 (fees 4): 40 speculative, net buy 60 becomes a lot.
    add_event(
        conn, acc, inst, "BUY", date(2025, 6, 10), "100", "500", "50000",
        fees="10.00", exec_time="09:15:00",
    )
    add_event(
        conn, acc, inst, "SELL", date(2025, 6, 10), "40", "510", "20400",
        fees="4.00", exec_time="14:00:00",
    )
    # The CDSL credit next day is the delivery of the net 60 bought shares; settlement hides it.
    add_event(
        conn, acc, inst, "TRANSFER_IN", date(2025, 6, 11), "60", "500", "30000",
        detail={
            "cdsl_depository_txn": True,
            "narration": "Market Purchase",
            "cost_known": False,
            "acquired_known": False,
        },
    )
    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = replay_lots(ledger)
    # Matched speculative 40, delivered net buy lot 60, old lot untouched, CDSL row settled/hidden.
    assert len(rep.speculative_matches) == 1 and rep.speculative_matches[0].units == Decimal("40")
    assert not any(ev.event_type == "TRANSFER_IN" for ev in ledger.events)
    lots = sorted(
        (lot for lot in rep.open_lots if lot.instrument_id == inst),
        key=lambda lot: lot.acq_date,
    )
    assert [(lot.acq_date, lot.remaining_units) for lot in lots] == [
        (date(2020, 5, 1), Decimal("100")),
        (date(2025, 6, 10), Decimal("60")),
    ]
    assert lots[1].remaining_cost == Decimal("30000.00")
    assert lots[1].remaining_fees == Decimal("6.00")
    assert lots[0].remaining_cost == Decimal("40000")
    holdings = {h.instrument_id: h for h in compute_holdings(ledger, rep, pan=PAN)}
    assert holdings[inst].units == Decimal("160")
    assert holdings[inst].cost_known is True
    gains = realized_gains(ledger, "2025-26", PAN)
    assert gains.rows == []
    assert len(gains.speculative_rows) == 1 and gains.speculative_rows[0].units == Decimal("40")
    conn.close()


def test_intraday_net_sell_beyond_lots_leaves_unmatched_units(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01025")
    add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "2", "100", "200", exec_time="09:15:00")
    add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "5", "110", "550", exec_time="14:00:00")
    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    rep = replay_lots(ledger)
    assert [m.units for m in rep.speculative_matches] == [Decimal("2")]
    assert [(u.date, u.units, u.event_type) for u in rep.unmatched_disposals] == [
        (date(2025, 6, 10), Decimal("3"), "SELL")
    ]
    gains = realized_gains(ledger, "2025-26", PAN)
    assert gains.rows == []
    assert len(gains.speculative_rows) == 1 and gains.speculative_rows[0].units == Decimal("2")
    (ir,) = gains.incomplete_rows
    assert ir.status == "needs_earlier_purchase" and ir.units == Decimal("3")
    conn.close()


def test_xirr_cashflows_use_only_delivered_remainders(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    inst = _instrument(conn, isin="INE111A01026")
    add_event(conn, acc, inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    ledger_before = load_ledger(conn, as_of=date(2026, 3, 31))
    before = portfolio_cashflows(ledger_before, instrument_id=inst)
    assert before == [(date(2020, 5, 1), Decimal("-40000"))]
    rate_before = xirr_for_instrument(
        ledger_before, inst, pan=PAN, current_value=Decimal("50000")
    )

    # A fully matched same-day round trip does not change the investment cash flows or XIRR.
    add_event(
        conn, acc, inst, "BUY", date(2025, 6, 10), "50", "500", "25000",
        fees="5.00", exec_time="09:15:00",
    )
    add_event(
        conn, acc, inst, "SELL", date(2025, 6, 10), "50", "505", "25250",
        fees="6.00", stt="2.00", exec_time="14:00:00",
    )
    ledger_after = load_ledger(conn, as_of=date(2026, 3, 31))
    assert portfolio_cashflows(ledger_after, instrument_id=inst) == before
    rate_after = xirr_for_instrument(
        ledger_after, inst, pan=PAN, current_value=Decimal("50000")
    )
    assert rate_after == rate_before

    # A partial match leaves only the delivered net buy as a cash flow.
    inst2 = _instrument(conn, isin="INE111A01027")
    add_event(conn, acc, inst2, "BUY", date(2020, 5, 1), "100", "400", "40000")
    add_event(
        conn, acc, inst2, "BUY", date(2025, 6, 10), "80", "500", "40000",
        fees="8.00", exec_time="09:15:00",
    )
    add_event(
        conn, acc, inst2, "SELL", date(2025, 6, 10), "30", "510", "15300",
        fees="3.00", exec_time="14:00:00",
    )
    ledger2 = load_ledger(conn, as_of=date(2026, 3, 31))
    cfs2 = portfolio_cashflows(ledger2, instrument_id=inst2)
    # Intraday 30 slice is not a flow; delivered net buy 50 (cost 25000 + fees 5) is.
    assert cfs2 == [
        (date(2020, 5, 1), Decimal("-40000")),
        (date(2025, 6, 10), Decimal("-25005.00")),
    ]
    conn.close()


# --------------------------------------------------------------------------------------
# Replay/checkpoints, API/MCP, and independent randomized model
# --------------------------------------------------------------------------------------


def test_replay_lots_and_checkpoints_agree_with_intraday_and_unmatched(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    other = _account(conn, external_id="TB-2")
    inst = _instrument(conn, isin="INE111A01021")
    inst2 = _instrument(conn, isin="INE111A01022", name="Second Ltd")
    # Opening inventory, intraday round trip, a back-dated buy, a full sell, and an unmatched net sell.
    add_event(conn, acc, inst, "BUY", date(2024, 5, 1), "100", "100", "10000", fees="10")
    add_event(conn, acc, inst, "BUY", date(2025, 6, 10), "80", "120", "9600", fees="8", exec_time="09:15:00")
    add_event(conn, acc, inst, "SELL", date(2025, 6, 10), "50", "130", "6500", fees="5", stt="2", exec_time="10:00:00")
    add_event(conn, acc, inst, "SELL", date(2025, 6, 11), "100", "140", "14000", fees="10")
    add_event(conn, acc, inst, "BUY", date(2025, 6, 12), "10", "135", "1350", fees="1")
    add_event(conn, other, inst, "SELL", date(2025, 6, 13), "25", "150", "3750", fees="2")
    add_event(conn, acc, inst2, "BUY", date(2025, 6, 10), "5", "200", "1000")
    add_event(conn, acc, inst2, "SELL", date(2025, 6, 15), "9", "210", "1890")
    add_event(conn, acc, inst2, "BUY", date(2025, 6, 16), "4", "220", "880")

    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    dates = sorted({ev.trade_date for ev in ledger.events})
    cps = replay_checkpoints(ledger, dates)
    for i, d in enumerate(dates):
        rep_d = replay_lots(ledger, as_of=d)
        for key, units in rep_d.units_by_acc_inst.items():
            lots = [lot for lot in rep_d.open_lots if (lot.account_id, lot.instrument_id) == key and lot.remaining_units > ZERO]
            expected_units = sum((lot.remaining_units for lot in lots), ZERO)
            expected_cost = sum((lot.remaining_cost + lot.remaining_fees for lot in lots), ZERO)
            expected_known = sum(
                (lot.remaining_cost + lot.remaining_fees for lot in lots if lot.cost_known), ZERO
            )
            assert units == expected_units
            assert cps[key][i][0] == expected_units
            assert cps[key][i][1] == expected_cost
            assert cps[key][i][3] == expected_known
    # Holdings and unmatched sales see the same replay result.
    family = compute_holdings(ledger, replay_lots(ledger), pan=PAN)
    by_inst = {h.instrument_id: h for h in family}
    assert by_inst[inst].units == Decimal("15")  # 100 - 100 + 10 + 80 - 50 - 25? see replay below
    rep_all = replay_lots(ledger)
    unmatched = [u for u in rep_all.unmatched_disposals if u.instrument_id == inst2]
    assert [(u.account_id, u.date, u.units) for u in unmatched] == [
        (acc, date(2025, 6, 15), Decimal("4"))
    ]
    conn.close()


# --- API and MCP -----------------------------------------------------------------------


@pytest.fixture
def api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fixed = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2025-01-01')",
            (PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES ('demat', 'TestBroker', 'TB-1', ?, '2025-01-01')",
            (PAN,),
        ).lastrowid
    inst = _instrument(conn, isin="INE111A01023")
    add_event(conn, int(acc), inst, "BUY", date(2020, 5, 1), "100", "400", "40000")
    add_event(conn, int(acc), inst, "BUY", date(2026, 6, 10), "50", "500", "25000", fees="5", exec_time="09:15:00")
    add_event(conn, int(acc), inst, "SELL", date(2026, 6, 10), "50", "510", "25500", fees="6", stt="2", exec_time="14:00:00")
    with client:
        yield cfg, conn, client
    conn.close()


def test_api_and_mcp_report_speculative_section_separately(api_env) -> None:
    cfg, conn, client = api_env
    pid = pan_ids(conn)[PAN]
    data = client.get(f"/api/gains?fy={FY}&pan_id={pid}").json()
    assert data["rows"] == [] and data["ltcg_112a_gain"] == "0.00"
    assert data["speculative_gain"] == "489.00"  # 25500 - 6 - 25000 - 5
    assert data["speculative_rule_status"] == "not_verified"
    assert "intraday-speculative" in data["speculative_rule_ref"]
    note = data["speculative_note"].lower()
    assert "not verified" in note and "slab" in note
    assert "set off only against speculation profit" in note
    assert "not included" in note or "not in" in note
    (row,) = data["speculative_rows"]
    assert row["units"] == "50.0000"
    assert row["buy_amount"] == "25000.00" and row["buy_fees"] == "5.00"
    assert row["sale_amount"] == "25500.00" and row["sale_fees"] == "6.00"
    assert row["buy_stt"] == "0.00" and row["sale_stt"] == "2.00" and row["gain"] == "489.00"
    assert data["stcg_111a_gain"] == "0.00" and data["estimated_stcg_111a_tax"] == "0.00"
    assert data["ltcg_112a_headroom"] == "125000.00"

    csv_r = client.get(f"/api/gains/schedule-112a.csv?fy={FY}&pan_id={pid}")
    assert csv_r.status_code == 200
    assert "Test Equity Ltd" not in csv_r.text

    harvest = client.get(f"/api/gains/harvest?fy={FY}&pan_id={pid}").json()
    assert harvest["ltcg_112a_realized"] == "0.00" and harvest["stcg_realized"] == "0.00"

    mcp = create_mcp_server(cfg)
    res = asyncio.run(mcp.call_tool("get_realized_gains", {"pan": PAN, "fy": FY, "include_rows": True}))
    sc = getattr(res, "structured_content", None)
    payload = sc.get("result", sc) if isinstance(sc, dict) else res
    assert payload["speculative_gain"] == "489.00"
    assert payload["speculative_rows_count"] == 1
    assert payload["speculative_rule_status"] == "not_verified"
    (mrow,) = payload["speculative_rows"]
    assert mrow["gain"] == "489.00" and mrow["sale_stt"] == "2.00"
    fam = asyncio.run(mcp.call_tool("get_realized_gains", {"fy": FY}))
    fsc = getattr(fam, "structured_content", None)
    fpayload = fsc.get("result", fsc) if isinstance(fsc, dict) else fam
    assert fpayload["speculative_gain"] == "489.00"
    assert fpayload["speculative_rows_count"] == 1
    assert len(fpayload["speculative_rows"]) == 1
    conn.close()


# --------------------------------------------------------------------------------------
# Regression: portfolios with no same-day buy+sell in one account are unchanged
# --------------------------------------------------------------------------------------


def _canon(obj: Any) -> Any:
    if is_dataclass(obj):
        return {f.name: _canon(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, dict):
        return {str(k): _canon(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if isinstance(obj, (list, tuple)):
        return [_canon(v) for v in obj]
    if isinstance(obj, Decimal):
        return format(obj, "f")
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    return obj


_SEED_GAIN_FIELDS = (
    "fy",
    "pan",
    "rows",
    "stcg_111a_gain",
    "stcg_slab_gain",
    "ltcg_112a_gain",
    "ltcg_112_gain",
    "exempt_gain",
    "ltcg_112a_exemption_limit",
    "ltcg_112a_exemption_used",
    "ltcg_112a_taxable",
    "ltcg_112a_headroom",
    "estimated_stcg_111a_tax",
    "estimated_ltcg_112a_tax",
    "estimated_ltcg_112_tax",
    "rows_filter",
    "incomplete_rows",
    "excluded_sales_count",
)
_SEED_REPLAY_FIELDS = ("open_lots", "closed_matches", "cash_balances", "units_by_acc_inst", "unmatched_disposals")
_SEED_DEMO_DIGEST = "6b7f840f8d6cc001c4fd278db7f545acacd2cf289aab210ceb78f654366ffbb3"


def test_seed_demo_and_no_intraday_figures_match_golden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    assert rep.speculative_matches == []
    pans = sorted(ledger.pans)
    payload = {
        "replay": {name: _canon(getattr(rep, name)) for name in _SEED_REPLAY_FIELDS},
        "holdings": {p: _canon(compute_holdings(ledger, rep, pan=p)) for p in pans},
        "gains": {
            f"{p}|{fy}": {
                name: _canon(getattr(realized_gains(ledger, fy, p, replay=rep), name))
                for name in _SEED_GAIN_FIELDS
            }
            for p in pans
            for fy in ("2024-25", "2025-26", "2026-27")
        },
        "checkpoints": _canon(replay_checkpoints(ledger, sorted({ev.trade_date for ev in ledger.events}))),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest == _SEED_DEMO_DIGEST
    for p in pans:
        assert realized_gains(ledger, "2026-27", p, replay=rep).speculative_rows == []
    conn.close()


# --------------------------------------------------------------------------------------
# Randomized property test against an independent simple model
# --------------------------------------------------------------------------------------


def _split_value(total: Decimal, slice_units: list[Decimal]) -> list[Decimal]:
    total_qty = sum(slice_units, ZERO)
    out: list[Decimal] = []
    allocated = ZERO
    for q in slice_units[:-1]:
        part = (total * q / total_qty).quantize(MONEY)
        out.append(part)
        allocated += part
    out.append(total - allocated)
    return out


def _model_side_allocations(
    pairs: list[tuple[LedgerEvent, LedgerEvent, Decimal]],
    fills: list[LedgerEvent],
    side: str,
) -> tuple[
    dict[int, tuple[Decimal, Decimal, Decimal, Decimal]],
    dict[int, tuple[Decimal, Decimal, Decimal, Decimal]],
]:
    per_event: dict[int, list[tuple[int, Decimal]]] = {}
    for idx, (b_ev, s_ev, q) in enumerate(pairs):
        eid = b_ev.id if side == "buy" else s_ev.id
        per_event.setdefault(eid, []).append((idx, q))
    all_alloc: dict[int, tuple[Decimal, Decimal, Decimal, Decimal]] = {}
    remainder: dict[int, tuple[Decimal, Decimal, Decimal, Decimal]] = {}
    for fill in fills:
        if fill.id not in per_event:
            continue
        items = per_event[fill.id]
        qlist = [q for _, q in items]
        delivered = abs(fill.quantity) - sum(qlist, ZERO)
        if delivered > ZERO:
            qlist = qlist + [delivered]
        amounts = _split_value(fill.amount, qlist)
        fees = _split_value(fill.fees, qlist)
        stts = _split_value(Decimal(str(fill.detail.get("stt", "0"))), qlist)
        for i, (idx, q) in enumerate(items):
            all_alloc[idx] = (q, amounts[i], fees[i], stts[i])
        if delivered > ZERO:
            remainder[fill.id] = (delivered, amounts[-1], fees[-1], stts[-1])
        else:
            remainder[fill.id] = (ZERO, ZERO, ZERO, ZERO)
    return all_alloc, remainder


def _model_replay(ledger: Ledger, as_of: date | None = None):
    """A small independent model of the same-day matching and FIFO rules (issue #16)."""
    cutoff = as_of or ledger.as_of
    events = [
        ev
        for ev in ledger.events
        if ev.trade_date <= cutoff
        and ledger.accounts[ev.account_id].status != "superseded"
        and ledger.accounts[ev.account_id].superseded_by is None
    ]
    by_key: dict[tuple[int, int], list[LedgerEvent]] = {}
    for ev in events:
        by_key.setdefault((ev.account_id, ev.instrument_id), []).append(ev)
    all_dates = sorted({ev.trade_date for ev in events})

    def fill_sort_key(ev: LedgerEvent) -> tuple[Any, ...]:
        return (
            str(ev.detail.get("order_execution_time") or ""),
            int(ev.detail.get("restored_root") or ev.id),
            ev.id,
        )

    spec: list[tuple[Any, ...]] = []
    closed: list[tuple[Any, ...]] = []
    unmatched: list[tuple[Any, ...]] = []
    open_lots: list[OpenLot] = []
    units_by_key: dict[tuple[int, int], Decimal] = {}
    cp_out: dict[tuple[int, int], list[tuple[Decimal, Decimal, None, Decimal]]] = {}

    for key, evs in sorted(by_key.items()):
        aid, iid = key
        inst = ledger.instruments[iid]
        eligible = inst.effective_kind in ("equity", "etf")
        by_day: dict[date, list[LedgerEvent]] = {}
        for ev in evs:
            by_day.setdefault(ev.trade_date, []).append(ev)

        lots: list[OpenLot] = []
        cp_list: list[tuple[Decimal, Decimal, None, Decimal]] = []
        for day in all_dates:
            day_evs = by_day.get(day, [])
            buys = sorted((e for e in day_evs if e.event_type == "BUY"), key=fill_sort_key)
            sells = sorted((e for e in day_evs if e.event_type == "SELL"), key=fill_sort_key)
            buy_remainder: dict[int, tuple[Decimal, Decimal, Decimal, Decimal]] = {}
            sell_remainder: dict[int, tuple[Decimal, Decimal, Decimal, Decimal]] = {}

            if eligible and buys and sells:
                total_b = sum((abs(e.quantity) for e in buys), ZERO)
                total_s = sum((abs(e.quantity) for e in sells), ZERO)
                match_qty = min(total_b, total_s)
                if match_qty > ZERO:
                    b_match: dict[int, Decimal] = {}
                    rem = match_qty
                    for e in buys:
                        take = min(abs(e.quantity), rem)
                        if take > ZERO:
                            b_match[e.id] = take
                        rem -= take
                        if rem <= ZERO:
                            break
                    s_match: dict[int, Decimal] = {}
                    rem = match_qty
                    for e in sells:
                        take = min(abs(e.quantity), rem)
                        if take > ZERO:
                            s_match[e.id] = take
                        rem -= take
                        if rem <= ZERO:
                            break
                    b_ids = [e.id for e in buys if e.id in b_match]
                    s_ids = [e.id for e in sells if e.id in s_match]
                    b_by_id = {e.id: e for e in buys}
                    s_by_id = {e.id: e for e in sells}
                    pairs: list[tuple[LedgerEvent, LedgerEvent, Decimal]] = []
                    bi = si = 0
                    b_left = b_match[b_ids[0]]
                    s_left = s_match[s_ids[0]]
                    while bi < len(b_ids) and si < len(s_ids):
                        q = min(b_left, s_left)
                        pairs.append((b_by_id[b_ids[bi]], s_by_id[s_ids[si]], q))
                        b_left -= q
                        s_left -= q
                        if b_left == ZERO:
                            bi += 1
                            if bi < len(b_ids):
                                b_left = b_match[b_ids[bi]]
                        if s_left == ZERO:
                            si += 1
                            if si < len(s_ids):
                                s_left = s_match[s_ids[si]]

                    b_alloc, buy_remainder = _model_side_allocations(pairs, buys, "buy")
                    s_alloc, sell_remainder = _model_side_allocations(pairs, sells, "sell")
                    for idx, (b_ev, s_ev, q) in enumerate(pairs):
                        bq, ba, bf, bstt = b_alloc[idx]
                        sq, sa, sf, sstt = s_alloc[idx]
                        assert bq == sq == q
                        spec.append((
                            b_ev.id, s_ev.id, aid, iid, day, q,
                            ba, bf, bstt, sa, sf, sstt,
                        ))

            for ev in buys:
                if ev.id in buy_remainder:
                    qty, amount, fees, _stt = buy_remainder[ev.id]
                else:
                    qty, amount, fees = abs(ev.quantity), ev.amount, ev.fees
                if qty <= ZERO:
                    continue
                lots.append(
                    OpenLot(
                        lot_id=ev.id,
                        account_id=aid,
                        instrument_id=iid,
                        owner_pan=ledger.accounts[aid].owner_pan,
                        acq_date=day,
                        event_type=ev.event_type,
                        original_units=qty,
                        remaining_units=qty,
                        unit_cost=amount / qty,
                        remaining_cost=amount,
                        remaining_fees=fees,
                        post_2018_split_factor=ONE,
                    )
                )
            for ev in sells:
                if ev.id in sell_remainder:
                    qty, amount, fees, stt = sell_remainder[ev.id]
                else:
                    qty = abs(ev.quantity)
                    amount = ev.amount
                    fees = ev.fees
                    stt = Decimal(str(ev.detail.get("stt", "0")))
                if qty <= ZERO:
                    continue
                total_qty = qty
                sale_rem = amount
                fee_rem = fees
                stt_rem = stt
                while qty > ZERO and lots:
                    lot = lots[0]
                    take = min(qty, lot.remaining_units)
                    if take == lot.remaining_units:
                        cost = lot.remaining_cost
                        acq_fee = lot.remaining_fees
                        lots.pop(0)
                    else:
                        frac = take / lot.remaining_units
                        cost = lot.remaining_cost * frac
                        acq_fee = lot.remaining_fees * frac
                        lot.remaining_units -= take
                        lot.remaining_cost -= cost
                        lot.remaining_fees -= acq_fee
                    if take == qty:
                        slice_sale, slice_fee, slice_stt = sale_rem, fee_rem, stt_rem
                    else:
                        frac = take / total_qty
                        slice_sale = amount * frac
                        slice_fee = fees * frac
                        slice_stt = stt * frac
                        sale_rem -= slice_sale
                        fee_rem -= slice_fee
                        stt_rem -= slice_stt
                    closed.append((
                        ev.id, ev.event_type, lot.lot_id, aid, iid,
                        lot.acq_date, day, take, cost, acq_fee,
                        slice_sale, slice_fee, slice_stt,
                    ))
                    qty -= take
                if qty > ZERO:
                    unmatched.append((aid, iid, day, qty, ev.id, ev.event_type, True, True))

            units = sum((lot.remaining_units for lot in lots), ZERO)
            cost = sum((lot.remaining_cost + lot.remaining_fees for lot in lots), ZERO)
            known = sum((lot.remaining_cost + lot.remaining_fees for lot in lots if lot.cost_known), ZERO)
            cp_list.append((units, cost, None, known))

        open_lots.extend(lot for lot in lots if lot.remaining_units > ZERO)
        units_by_key[key] = sum((lot.remaining_units for lot in lots), ZERO)
        cp_out[key] = cp_list

    return spec, closed, unmatched, open_lots, units_by_key, cp_out


@pytest.mark.parametrize("seed", range(40))
def test_randomized_portfolios_match_independent_model(seed: int) -> None:
    rng = random.Random(seed)
    pans = ["ABCDE1234F", "FGHIJ5678K", "PQRST6789K", "ZZZZZ9999Z"]
    accounts = [
        Account(i + 1, "demat", "TestBroker", f"TB-{i + 1}", pans[i], "single", None, "active", None)
        for i in range(4)
    ]
    instruments = [
        Instrument(1, "equity", "INE900A01011", None, "EQ1", "NSE", "Equity One", None, "Equity", None, None, None, None, None, None, "INR", {}),
        Instrument(2, "etf", "INF900A01012", None, "ETF1", "NSE", "ETF One", None, "Equity", None, None, None, None, None, None, "INR", {}),
        Instrument(3, "mutual_fund", "INF900A01013", None, None, None, "Fund One", None, "Equity", None, None, None, None, None, None, "INR", {}),
        Instrument(4, "sgb", "IN0020250114", None, None, None, "SGB One", None, None, None, None, None, None, None, None, "INR", {}),
    ]
    days = [date(2025, 4, 1) + timedelta(days=k * 3) for k in range(7)]
    events: list[LedgerEvent] = []
    next_id = 1

    def add(ev_type: str, aid: int, iid: int, day: date, qty: Decimal, price: Decimal, fees: Decimal, stt: Decimal, exec_time: str | None) -> None:
        nonlocal next_id
        amount = (qty * price).quantize(MONEY)
        detail: dict[str, Any] = {}
        if exec_time:
            detail["order_execution_time"] = exec_time
        if stt:
            detail["stt"] = str(stt)
        events.append(
            LedgerEvent(
                id=next_id, event_type=ev_type, account_id=aid, instrument_id=iid,
                trade_date=day, settle_date=None, quantity=qty, price=price, amount=amount,
                fees=fees, currency="INR", related_event_id=None, source_kind="manual",
                import_file_id=None, dedup_key=f"k{next_id}", occurrence_index=0, detail=detail,
            )
        )
        next_id += 1

    # Initial inventory for each account/instrument.
    for aid in range(1, 5):
        for iid in range(1, 5):
            if rng.random() < 0.7:
                qty = Decimal(rng.randint(5, 40))
                add("BUY", aid, iid, days[0], qty, Decimal(rng.randint(50, 300)), Decimal(rng.randint(0, 20)) / 10, ZERO, None)
    # Random same-day and cross-day fills.
    for day in days[1:]:
        for aid in range(1, 5):
            for iid in range(1, 5):
                for _ in range(rng.randint(0, 4)):
                    ev_type = rng.choice(("BUY", "SELL"))
                    qty = Decimal(rng.randint(1, 15))
                    price = Decimal(rng.randint(40, 350))
                    fees = Decimal(rng.randint(0, 30)) / 10
                    stt = Decimal(rng.randint(0, 12)) / 10 if ev_type == "SELL" else ZERO
                    exec_time = rng.choice(("09:15:00", "10:00:00", "09:15:00", "14:30:00"))
                    add(ev_type, aid, iid, day, qty, price, fees, stt, exec_time)
    rng.shuffle(events)
    ledger = Ledger(
        as_of=days[-1],
        pans={},
        accounts={a.id: a for a in accounts},
        instruments={i.id: i for i in instruments},
        events=events,
        corporate_actions={},
        prices_by_inst={},
        scheme_classes={},
        nav_2018={},
        snapshots=[],
        mf_holdings={},
        import_latest_dates={},
    )

    spec_expected, closed_expected, unmatched_expected, lots_expected, units_expected, cp_expected = _model_replay(ledger)
    rep = replay_lots(ledger)
    got_spec = sorted(
        (
            m.buy_event_id, m.sell_event_id, m.account_id, m.instrument_id, m.trade_date,
            m.units, m.buy_amount, m.buy_fees, m.buy_stt, m.sale_amount, m.sale_fees, m.sale_stt,
        )
        for m in rep.speculative_matches
    )
    assert got_spec == sorted(spec_expected)
    got_closed = sorted(
        (
            m.sell_event_id, m.sell_event_type, m.lot_id, m.account_id, m.instrument_id,
            m.acq_date, m.sell_date, m.units, m.cost_amount, m.allocated_acq_fees,
            m.sale_amount, m.allocated_sell_fees, m.stt,
        )
        for m in rep.closed_matches
    )
    assert got_closed == sorted(closed_expected)
    got_unmatched = sorted(
        (u.account_id, u.instrument_id, u.date, u.units, u.event_id, u.event_type, u.taxable, u.sale_price_known)
        for u in rep.unmatched_disposals
    )
    assert got_unmatched == sorted(unmatched_expected)
    got_units = {k: v for k, v in rep.units_by_acc_inst.items() if v != ZERO}
    exp_units = {k: v for k, v in units_expected.items() if v != ZERO}
    assert got_units == exp_units

    got_lots = sorted(
        (
            lot.lot_id, lot.account_id, lot.instrument_id, lot.acq_date, lot.original_units,
            lot.remaining_units, lot.remaining_cost, lot.remaining_fees,
        )
        for lot in rep.open_lots
        if lot.remaining_units > ZERO
    )
    expected_lots = sorted(
        (
            lot.lot_id, lot.account_id, lot.instrument_id, lot.acq_date, lot.original_units,
            lot.remaining_units, lot.remaining_cost, lot.remaining_fees,
        )
        for lot in lots_expected
    )
    assert got_lots == expected_lots

    # Checkpoints equal the independent model's state at every event date.
    dates = sorted({ev.trade_date for ev in events})
    cps = replay_checkpoints(ledger, dates)
    assert set(cps) == set(cp_expected)
    for key, expected_list in cp_expected.items():
        assert cps[key] == expected_list
    for i, d in enumerate(dates):
        rep_d = replay_lots(ledger, as_of=d)
        for key, expected_list in cp_expected.items():
            lots_d = [
                lot
                for lot in rep_d.open_lots
                if (lot.account_id, lot.instrument_id) == key and lot.remaining_units > ZERO
            ]
            assert expected_list[i][0] == sum((lot.remaining_units for lot in lots_d), ZERO)
            assert expected_list[i][1] == sum(
                (lot.remaining_cost + lot.remaining_fees for lot in lots_d), ZERO
            )
    assert rep.units_by_acc_inst.keys() == units_expected.keys()
