"""Tests for read-time currency conversion of foreign trades and valuations (#329)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.income import compute_income
from chavanni.core.analytics.lookthrough import compute_look_through
from chavanni.core.analytics.overview import compute_overview
from chavanni.core.analytics.returns import (
    day_change_summary,
    portfolio_cashflows,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
)
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.fx import delete_manual_fx_rate, set_manual_fx_rate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ledger.cache import LedgerCache
from chavanni.core.ledger.corporate_actions import (
    CorporateActionError,
    create_action,
    parse_draft,
)
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    latest_price,
    load_ledger,
    replay_lots,
    tax_basis_ledger,
)
from chavanni.core.ledger.listing import set_indian_listed
from chavanni.core.ledger.mutations import delete_events, insert_manual_event
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    CUSTOM_ASSET_TAX_UNSUPPORTED,
    FX_RATE_MISSING,
    PRICE_MISSING,
    PURCHASE_DATE_UNKNOWN,
    holding_quality,
)
from chavanni.core.ledger_export import export_ledger_archive, parse_ledger_export
from chavanni.core.pans import pan_id_for
from chavanni.core.tax.gains import realized_gains, tax_harvesting
from chavanni.core.tax.pack import build_tax_pack
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.support.app import client_for as _signed_in
from tests.support.app import mcp_call

PAN_A = "ABCDE1234F"
_SEQ = 0


def _make_db(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Me', 1, '2026-01-01')",
            (PAN_A,),
        )
    return cfg, conn


def _add_account(
    conn: sqlite3.Connection,
    *,
    kind: str = "broker",
    institution: str = "E*TRADE",
    external_id: str = "ET-1",
    pan: str = PAN_A,
) -> int:
    return int(
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01')",
            (kind, institution, external_id, pan),
        ).lastrowid
    )


def _add_instrument(
    conn: sqlite3.Connection,
    *,
    kind: str = "equity",
    name: str = "Acme Corp",
    ticker: str | None = "ACME",
    isin: str | None = "US0000000001",
    currency: str = "USD",
    exchange: str = "NASDAQ",
    metadata: dict[str, object] | None = None,
) -> int:
    return int(
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, isin, ticker, exchange, name, currency, json.dumps(metadata or {})),
        ).lastrowid
    )


def _add_event(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    instrument_id: int,
    event_type: str,
    trade_date: str,
    quantity: str,
    price: str,
    amount: str,
    fees: str = "0",
    currency: str | None = None,
    source_kind: str = "manual",
    detail: dict[str, object] | None = None,
) -> int:
    global _SEQ
    _SEQ += 1
    if currency is None:
        row = conn.execute(
            "SELECT currency FROM instruments WHERE id = ?", (instrument_id,)
        ).fetchone()
        currency = str(row["currency"] or "INR")
    return int(
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                currency, source_kind, dedup_key, occurrence_index, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, '2026-01-01')
            """,
            (
                event_type,
                account_id,
                instrument_id,
                trade_date,
                quantity,
                price,
                amount,
                fees,
                currency,
                source_kind,
                f"fx-test-{_SEQ}",
                json.dumps(detail or {}),
            ),
        ).lastrowid
    )


def _add_price(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    as_of: str,
    price: str,
    prev_close: str | None = None,
    source: str = "yahoo_us",
    currency: str | None = None,
) -> None:
    if currency is None:
        row = conn.execute(
            "SELECT currency FROM instruments WHERE id = ?", (instrument_id,)
        ).fetchone()
        currency = str(row["currency"] or "INR")
    conn.execute(
        "INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (instrument_id, as_of, source, price, prev_close, currency),
    )


def _add_fx(conn: sqlite3.Connection, as_of: str, rate: str, *, base: str = "USD") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO fx_rates (base, quote, as_of, source, rate) "
        "VALUES (?, 'INR', ?, 'manual', ?)",
        (base, as_of, rate),
    )


def test_sample_trade_book_tax_and_native_gains(tmp_path: Path) -> None:
    """Issue #329 sample trade: buy $1,500 on 2024-01-15, sell $2,200 on 2026-11-20."""
    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(conn)
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="10",
            price="150",
            amount="1500",
        )
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="SELL",
            trade_date="2026-11-20",
            quantity="10",
            price="220",
            amount="2200",
        )

    as_of = date(2026, 11, 30)
    book_ledger = load_ledger(conn, as_of=as_of, basis="book")
    tax_ledger = load_ledger(conn, as_of=as_of, basis="tax")
    native_ledger = load_ledger(conn, as_of=as_of, basis="native")
    conn.close()

    book_rep = replay_lots(book_ledger)
    tax_rep = replay_lots(tax_ledger)
    native_rep = replay_lots(native_ledger)

    assert len(book_rep.closed_matches) == 1
    bm = book_rep.closed_matches[0]
    tm = tax_rep.closed_matches[0]
    nm = native_rep.closed_matches[0]

    assert bm.sale_amount - bm.cost_amount == Decimal("79415.00")
    assert tm.sale_amount - tm.cost_amount == Decimal("83422.00")
    assert nm.sale_amount - nm.cost_amount == Decimal("700")

    # Verify realized_gains on book and tax report those exact gains on the manual-tax row.
    book_gains = realized_gains(book_ledger, "2026-27", PAN_A)
    tax_gains = realized_gains(tax_ledger, "2026-27", PAN_A)
    assert book_gains.incomplete_rows[0].gain == Decimal("79415.00")
    assert tax_gains.incomplete_rows[0].gain == Decimal("83422.00")


def test_rupee_only_cache_shares_single_object_across_all_bases(tmp_path: Path) -> None:
    """With no foreign holding, book, tax and native return the exact same cached Ledger."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn, institution="Zerodha", external_id="Z-1")
        inst = _add_instrument(
            conn, name="Infosys Ltd", ticker="INFY", isin="INE009A01021", currency="INR", exchange="NSE"
        )
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="10",
            price="1500",
            amount="15000",
            currency="INR",
        )
    conn.close()

    cache = LedgerCache(cfg.db_path)
    try:
        as_of = date(2026, 11, 20)
        l_book = cache.get(as_of, basis="book")
        l_tax = cache.get(as_of, basis="tax")
        l_native = cache.get(as_of, basis="native")
        assert l_book is l_tax
        assert l_book is l_native
        assert l_book.basis == "book"
        assert l_book.fx_store is None
        assert l_book.has_foreign_currency is False

        # Adding an FX rate to a rupee-only DB must not invalidate the cached Ledger.
        other = connect_rw(cfg.db_path)
        try:
            set_manual_fx_rate(other, base="USD", as_of=date(2024, 1, 15), rate="83.00")
        finally:
            other.close()
        assert cache.get(as_of, basis="book") is l_book
    finally:
        cache.close()


def test_totals_refuse_native_ledger_while_holdings_allow_it(tmp_path: Path) -> None:
    """Totals, returns, overview, income, look-through, tax and Quality refuse basis='native'."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(conn)
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="10",
            price="150",
            amount="1500",
        )
        _add_price(conn, instrument_id=inst, as_of="2024-02-01", price="175", prev_close="170")

    as_of = date(2024, 2, 1)
    native = load_ledger(conn, as_of=as_of, basis="native")
    book = load_ledger(conn, as_of=as_of, basis="book")
    assert native.basis == "native"

    native_holdings = compute_holdings(native)
    assert len(native_holdings) == 1
    assert native_holdings[0].currency == "USD"
    assert native_holdings[0].cost_basis == Decimal("1500")
    assert native_holdings[0].market_value == Decimal("1750")

    with pytest.raises(ValueError, match="native"):
        portfolio_totals(native, native_holdings)
    with pytest.raises(ValueError, match="native"):
        day_change_summary(native_holdings)
    with pytest.raises(ValueError, match="native"):
        twr_and_series(native, date(2024, 1, 1), as_of)
    with pytest.raises(ValueError, match="native"):
        portfolio_cashflows(native)
    with pytest.raises(ValueError, match="native"):
        compute_overview(native, conn, cfg, pan=PAN_A, bucket="all", period="1Y", today=as_of)
    with pytest.raises(ValueError, match="native"):
        compute_income(native, "2023-24", pan=PAN_A)
    with pytest.raises(ValueError, match="native"):
        compute_look_through(native, pan=PAN_A)
    with pytest.raises(ValueError, match="native"):
        realized_gains(native, "2023-24", PAN_A)
    with pytest.raises(ValueError, match="native"):
        tax_harvesting(native, "2023-24", PAN_A)
    with pytest.raises(ValueError, match="native"):
        build_data_health(native, conn, cfg, pan=PAN_A, today=as_of)

    book_gains = realized_gains(book, "2023-24", PAN_A)
    book_income = compute_income(book, "2023-24", pan=PAN_A)
    with pytest.raises(ValueError, match="native"):
        build_tax_pack(ledger=native, gains=book_gains, income=book_income)
    conn.close()


def test_all_three_bases_match_identical_lots_across_actions_transfers_and_missing_rate(
    tmp_path: Path,
) -> None:
    """Book, tax and native match the exact same lots, units and dates even with missing rates."""
    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        broker_a = _add_account(conn, institution="Broker A", external_id="A-1")
        broker_b = _add_account(conn, institution="Broker B", external_id="B-1")
        inst = _add_instrument(conn, name="Foreign Co", ticker="FCO", isin="US0000000010")
        # Two buys on the same day with different prices (tests native content tie-breaking),
        # plus a non-manual BUY on a pre-archive date (missing FX rate, must NOT look like
        # a zero-amount statement merger allotment).
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2019-06-15",
            quantity="5",
            price="100",
            amount="500",
            source_kind="broker_csv",
        )
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="10",
            price="120",
            amount="1200",
        )
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="10",
            price="130",
            amount="1300",
        )
        # 2-for-1 split on 2024-03-01 and 1-for-5 bonus on 2024-05-01
        conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
            "VALUES (?, 'SPLIT', '2024-03-01', '2', '1', 'manual', '2026-01-01')",
            (inst,),
        )
        conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
            "VALUES (?, 'BONUS', '2024-05-01', '1', '5', 'manual', '2026-01-01')",
            (inst,),
        )
        # Partial transfer from Broker A to Broker B
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="TRANSFER_OUT",
            trade_date="2024-06-10",
            quantity="15",
            price="0",
            amount="0",
        )
        _add_event(
            conn,
            account_id=broker_b,
            instrument_id=inst,
            event_type="TRANSFER_IN",
            trade_date="2024-06-11",
            quantity="15",
            price="0",
            amount="0",
        )
        # Partial sales at both brokers
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="SELL",
            trade_date="2024-08-01",
            quantity="7",
            price="80",
            amount="560",
        )
        _add_event(
            conn,
            account_id=broker_b,
            instrument_id=inst,
            event_type="SELL",
            trade_date="2024-09-01",
            quantity="12",
            price="85",
            amount="1020",
        )

    as_of = date(2024, 10, 1)
    reps = {
        b: replay_lots(load_ledger(conn, as_of=as_of, basis=b))
        for b in ("book", "tax", "native")
    }
    conn.close()

    def _lot_sig(rep):
        return [
            (
                lot.lot_id,
                lot.account_id,
                lot.instrument_id,
                lot.acq_date,
                lot.event_type,
                lot.original_units,
                lot.remaining_units,
                lot.split_date,
            )
            for lot in rep.open_lots
        ]

    def _match_sig(rep):
        return [
            (
                m.sell_event_id,
                m.lot_id,
                m.account_id,
                m.acq_date,
                m.sell_date,
                m.units,
                m.split_date,
            )
            for m in rep.closed_matches
        ]

    assert _lot_sig(reps["book"]) == _lot_sig(reps["tax"]) == _lot_sig(reps["native"])
    assert _match_sig(reps["book"]) == _match_sig(reps["tax"]) == _match_sig(reps["native"])
    # Ensure the 2019-06-15 pre-archive BUY was NOT misread as a zero-amount credit and is in lots.
    assert any(m.acq_date == date(2019, 6, 15) for m in reps["book"].closed_matches)


def test_valuation_uses_valuation_date_fx_after_splits_and_preserves_both_dates(
    tmp_path: Path,
) -> None:
    """On a US holiday, a changed FX rate changes the rupee value; splits apply before FX."""
    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(conn)
        _add_fx(conn, "2024-01-11", "79.00")
        _add_fx(conn, "2024-01-12", "80.00")
        _add_fx(conn, "2024-01-15", "82.00")
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-12",
            quantity="10",
            price="100",
            amount="1000",
        )
        # Friday close $100; Monday 2024-01-15 is a US holiday (no Monday price)
        _add_price(conn, instrument_id=inst, as_of="2024-01-12", price="100", prev_close="99")

    fri_ledger = load_ledger(conn, as_of=date(2024, 1, 12), basis="book")
    mon_ledger = load_ledger(conn, as_of=date(2024, 1, 15), basis="book")

    fri_h = compute_holdings(fri_ledger)[0]
    mon_h = compute_holdings(mon_ledger)[0]

    assert fri_h.latest_price == Decimal("8000.00")
    assert fri_h.market_value == Decimal("80000.00")
    assert fri_h.price_date == date(2024, 1, 12)
    assert fri_h.fx_rate_date == date(2024, 1, 12)
    # Session-matched day change (#332): 10 * ($100 * 80 - $99 * 79) = ₹1,790.00
    assert fri_h.day_change == Decimal("1790.00")

    # Monday: same Friday $100 price, converted at Monday's 82.00 rate -> ₹8,200/share.
    assert mon_h.latest_price == Decimal("8200.00")
    assert mon_h.market_value == Decimal("82000.00")
    assert mon_h.price_date == date(2024, 1, 12)
    assert mon_h.fx_rate_date == date(2024, 1, 15)

    # Now add a 2-for-1 split on Saturday 2024-01-13: $100 adjusts to $50 BEFORE multiplying by 82.
    with write_tx(conn):
        conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
            "VALUES (?, 'SPLIT', '2024-01-13', '2', '1', 'manual', '2026-01-01')",
            (inst,),
        )
    mon_split = load_ledger(conn, as_of=date(2024, 1, 15), basis="book")
    mon_split_h = compute_holdings(mon_split)[0]
    assert mon_split_h.units == Decimal("20")
    assert mon_split_h.latest_price == Decimal("4100.00")
    assert mon_split_h.market_value == Decimal("82000.00")
    assert mon_split_h.price_date == date(2024, 1, 12)
    assert mon_split_h.fx_rate_date == date(2024, 1, 15)
    conn.close()


def test_foreign_shares_never_pool_across_brokers_and_transfers_carry_cost_and_date(
    tmp_path: Path,
) -> None:
    """Selling 10 with 6 at broker A leaves 4 unmatched; broker B is untouched. Transfers carry cost."""
    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        broker_a = _add_account(conn, institution="E*TRADE", external_id="ET-A")
        broker_b = _add_account(conn, institution="Schwab", external_id="SCH-B")
        inst = _add_instrument(conn)
        _add_fx(conn, "2024-01-15", "82.00")
        _add_fx(conn, "2024-02-15", "83.00")
        _add_fx(conn, "2024-03-15", "84.00")
        # 6 shares at Broker A, 10 shares at Broker B
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="6",
            price="100",
            amount="600",
        )
        _add_event(
            conn,
            account_id=broker_b,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-02-15",
            quantity="10",
            price="110",
            amount="1100",
        )
        # Sell 10 at Broker A -> must close only Broker A's 6 and leave 4 unmatched!
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="SELL",
            trade_date="2024-03-15",
            quantity="10",
            price="120",
            amount="1200",
        )

    ledger = load_ledger(conn, as_of=date(2024, 3, 20), basis="book")
    rep = replay_lots(ledger)
    assert len(rep.closed_matches) == 1
    assert rep.closed_matches[0].units == Decimal("6")
    assert rep.closed_matches[0].lot_account_id == broker_a
    assert len(rep.unmatched_disposals) == 1
    assert rep.unmatched_disposals[0].account_id == broker_a
    assert rep.unmatched_disposals[0].units == Decimal("4")
    # Broker B's 10 shares remain intact
    b_lots = [lot for lot in rep.open_lots if lot.account_id == broker_b]
    assert len(b_lots) == 1
    assert b_lots[0].remaining_units == Decimal("10")
    assert b_lots[0].remaining_cost == Decimal("91300.00")  # 1100 * 83

    # Partial transfer of 4 out of 10 shares from Broker B to Broker A (even on an FX gap day!)
    # must carry original purchase date 2024-02-15 and exact pro-rata rupee cost (4/10 * 91300).
    with write_tx(conn):
        _add_event(
            conn,
            account_id=broker_b,
            instrument_id=inst,
            event_type="TRANSFER_OUT",
            trade_date="2024-04-10",
            quantity="4",
            price="0",
            amount="0",
        )
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="TRANSFER_IN",
            trade_date="2024-04-11",
            quantity="4",
            price="0",
            amount="0",
        )
    ledger2 = load_ledger(conn, as_of=date(2024, 4, 20), basis="book")
    rep2 = replay_lots(ledger2)
    a_open = [lot for lot in rep2.open_lots if lot.account_id == broker_a]
    b_open = [lot for lot in rep2.open_lots if lot.account_id == broker_b]
    assert len(a_open) == 1 and len(b_open) == 1
    assert a_open[0].acq_date == date(2024, 2, 15)
    assert a_open[0].remaining_units == Decimal("4")
    assert a_open[0].remaining_cost == Decimal("36520.00")
    assert b_open[0].remaining_units == Decimal("6")
    assert b_open[0].remaining_cost == Decimal("54780.00")
    assert a_open[0].remaining_cost + b_open[0].remaining_cost == Decimal("91300.00")
    conn.close()


def test_missing_fx_on_purchase_sale_valuation_and_dividend(tmp_path: Path) -> None:
    """Missing FX rate marks figures unknown (`—`), names FX_RATE_MISSING in Quality, never ₹0."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        # 1) Purchase with missing FX (2019-06-15, pre-archive) + valid valuation on 2024-02-01
        inst_buy = _add_instrument(conn, name="Missing Buy FX", ticker="MBFX", isin="US0000000101")
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_buy,
            event_type="BUY",
            trade_date="2019-06-15",
            quantity="10",
            price="50",
            amount="500",
        )
        _add_price(conn, instrument_id=inst_buy, as_of="2024-02-01", price="80")

        # 2) Valid purchase + sale on SBI gap day 2020-05-31 (no FX rate)
        inst_sell = _add_instrument(conn, name="Missing Sale FX", ticker="MSFX", isin="US0000000102")
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_sell,
            event_type="BUY",
            trade_date="2020-02-10",
            quantity="5",
            price="100",
            amount="500",
        )
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_sell,
            event_type="SELL",
            trade_date="2020-05-31",
            quantity="5",
            price="120",
            amount="600",
        )
        # Also a TRANSFER_OUT with a native amount on gap day 2020-05-31: must stay out of gains!
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_buy,
            event_type="TRANSFER_OUT",
            trade_date="2020-05-31",
            quantity="2",
            price="60",
            amount="120",
        )
        # Foreign dividend on 2020-05-31 (missing FX)
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_buy,
            event_type="DIVIDEND",
            trade_date="2020-05-31",
            quantity="1",
            price="10",
            amount="10",
        )

        # 3) Opening balance with native USD cost but unknown purchase date -> PURCHASE_DATE_UNKNOWN
        inst_nodate = _add_instrument(conn, name="No Date FX", ticker="NDFX", isin="US0000000103")
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_nodate,
            event_type="OPENING_LOT",
            trade_date="2024-01-15",
            quantity="4",
            price="100",
            amount="400",
            detail={"cost_known": True, "acquired_known": False},
        )
        _add_price(conn, instrument_id=inst_nodate, as_of="2024-02-01", price="110")

    # Check as of 2024-02-01
    ledger = load_ledger(conn, as_of=date(2024, 2, 1), basis="book")
    rep = replay_lots(ledger)
    holdings = {h.instrument_id: h for h in compute_holdings(ledger, rep)}

    # Missing purchase rate: units kept (10 - 2 = 8), cost_basis None, market_value known!
    h_buy = holdings[inst_buy]
    assert h_buy.units == Decimal("8")
    assert h_buy.cost_known is False
    assert h_buy.cost_basis is None
    assert h_buy.unrealized_gain is None
    assert h_buy.market_value is not None and h_buy.market_value > Decimal("0")
    hq_buy = holding_quality(ledger, h_buy, replay=rep, pan=PAN_A)
    buy_codes = {r.code for r in hq_buy.reasons}
    assert FX_RATE_MISSING in buy_codes
    assert COST_UNKNOWN not in buy_codes
    fx_reason = next(r for r in hq_buy.reasons if r.code == FX_RATE_MISSING)
    assert fx_reason.link_path == "/settings?tab=system&fx_date=2019-06-15"

    # Opening balance without purchase date -> PURCHASE_DATE_UNKNOWN, NOT FX_RATE_MISSING
    h_nodate = holdings[inst_nodate]
    assert h_nodate.cost_basis is None
    hq_nodate = holding_quality(ledger, h_nodate, replay=rep, pan=PAN_A)
    nodate_codes = {r.code for r in hq_nodate.reasons}
    assert PURCHASE_DATE_UNKNOWN in nodate_codes
    assert FX_RATE_MISSING not in nodate_codes

    # Missing sale rate in FY 2020-21: SELL is in incomplete_rows and, as no rate would let the app
    # work out a sale this old, doesn't ask for one,
    # while TRANSFER_OUT on 2020-05-31 is NOT in gains!
    gains = realized_gains(ledger, "2020-21", PAN_A, replay=rep)
    assert len(gains.incomplete_rows) == 1
    inc_row = gains.incomplete_rows[0]
    assert inc_row.instrument_id == inst_sell
    assert inc_row.sale_consideration is None
    assert inc_row.gain is None
    assert inc_row.reasons == (CUSTOM_ASSET_TAX_UNSUPPORTED,)
    assert inc_row.status == "work_this_out_by_hand"
    assert rep.closed_matches[0].sale_fx_missing_date == date(2020, 5, 31)

    # Missing dividend rate in FY 2020-21: not silently dropped; row is kept with unknown amount.
    inc = compute_income(ledger, "2020-21", pan=PAN_A, replay=rep)
    assert inc.quality.state == "unknown"
    assert any(r.code == FX_RATE_MISSING for r in inc.quality.reasons)
    assert len(inc.events) == 1
    assert inc.events[0].amount is None
    assert inc.total_income is None
    assert inc.taxable_dividend is None
    assert inc.total_dividend is None

    # Missing valuation rate on gap day 2020-05-31 for inst_sell (if held on 2020-05-31):
    # create a held foreign share priced on 2020-05-29 and valued on 2020-05-31.
    with write_tx(conn):
        inst_val = _add_instrument(conn, name="Missing Val FX", ticker="MVFX", isin="US0000000104")
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst_val,
            event_type="BUY",
            trade_date="2020-02-10",
            quantity="10",
            price="100",
            amount="1000",
        )
        _add_price(conn, instrument_id=inst_val, as_of="2020-05-29", price="110")
        # Later price with rate exists on 2020-06-15 — TWR must NOT fall back to price_after or cost!
        _add_price(conn, instrument_id=inst_val, as_of="2020-06-15", price="120")

    val_ledger = load_ledger(conn, as_of=date(2020, 5, 31), basis="book", instrument_ids=[inst_val])
    val_rep = replay_lots(val_ledger)
    val_h = compute_holdings(val_ledger, val_rep)[0]
    assert val_h.latest_price is None
    assert val_h.market_value is None
    assert val_h.cost_basis is not None
    assert val_h.fx_missing_date == date(2020, 5, 31)
    val_hq = holding_quality(val_ledger, val_h, replay=val_rep, pan=PAN_A)
    assert {r.code for r in val_hq.reasons} == {FX_RATE_MISSING}
    assert PRICE_MISSING not in {r.code for r in val_hq.reasons}
    assert val_hq.reasons[0].link_path == "/settings?tab=system&fx_date=2020-05-31"

    val_totals = portfolio_totals(val_ledger, [val_h], pan=PAN_A, replay=val_rep)
    assert val_totals.net_worth is None
    assert val_totals.xirr.rate_pct is None
    assert returns_left_out(val_ledger, val_rep, pan=PAN_A).reasons[inst_val] == (FX_RATE_MISSING,)

    val_twr = twr_and_series(val_ledger, date(2020, 2, 10), date(2020, 5, 31), pan=PAN_A, replay=val_rep)
    assert val_twr.twr_pct is None
    # Chart must NOT plot cost as value on 2020-05-31!
    assert all(pt.as_of != date(2020, 5, 31) for pt in val_twr.points)

    val_lt = compute_look_through(val_ledger, pan=PAN_A, replay=val_rep)
    assert any(u.reason_code == FX_RATE_MISSING for u in val_lt.uncovered_holdings)
    assert not any(u.reason_code == PRICE_MISSING for u in val_lt.uncovered_holdings)

    dh = build_data_health(val_ledger, conn, cfg, pan=PAN_A, today=date(2020, 5, 31), replay=val_rep)
    fx_items = [it for it in dh["items"] if it["code"] == FX_RATE_MISSING]
    assert len(fx_items) == 1
    assert fx_items[0]["link_path"].startswith("/settings?")
    assert "tab=system" in fx_items[0]["link_path"]
    assert "fx_date=2020-05-31" in fx_items[0]["link_path"]

    # Monthly cashflow overview on 2020-06-15 sees the missing 2020-05-31 sale/dividend as unclear
    ov_ledger = load_ledger(conn, as_of=date(2020, 6, 15), basis="book", instrument_ids=[inst_sell])
    ov = compute_overview(
        ov_ledger, conn, cfg, pan=PAN_A, bucket="all", period="1Y", today=date(2020, 6, 15)
    )
    may_cf = next(m for m in ov.monthly_cashflows if m.month_key == "2020-05")
    assert may_cf.unclear is True
    assert may_cf.note is not None and "exchange rate" in may_cf.note.lower()
    conn.close()


def test_twr_survives_august_2021_fx_archive_gap(tmp_path: Path) -> None:
    """TWR skips non-flow monthly sample dates with missing FX instead of going blank."""
    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(conn)
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2020-02-10",
            quantity="10",
            price="100",
            amount="1000",
        )
        _add_price(conn, instrument_id=inst, as_of="2020-02-10", price="100")
        _add_price(conn, instrument_id=inst, as_of="2021-07-30", price="125")
        _add_price(conn, instrument_id=inst, as_of="2021-09-30", price="140")

    # Span both the 2020-05-31 month-end gap AND the Aug 3–17 2021 gap.
    ledger = load_ledger(conn, as_of=date(2021, 9, 30), basis="book")
    res = twr_and_series(ledger, date(2020, 2, 10), date(2021, 9, 30), pan=PAN_A)
    assert res.twr_pct is not None
    assert res.twr_pct > Decimal("0")
    assert all(pt.as_of != date(2020, 5, 31) for pt in res.points)
    conn.close()


def test_cache_refreshes_immediately_when_fx_rate_changes(tmp_path: Path) -> None:
    """A newly added, edited, or deleted manual FX rate takes effect without a restart."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(conn)
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2019-06-15",
            quantity="10",
            price="100",
            amount="1000",
        )
    conn.close()

    cache = LedgerCache(cfg.db_path)
    try:
        as_of = date(2024, 2, 1)
        l1 = cache.get(as_of, basis="book")
        assert compute_holdings(l1)[0].cost_basis is None

        writer = connect_rw(cfg.db_path)
        try:
            set_manual_fx_rate(writer, base="USD", as_of=date(2019, 6, 15), rate="70.00")
            l2 = cache.get(as_of, basis="book")
            assert l2 is not l1
            assert compute_holdings(l2)[0].cost_basis == Decimal("70000.00")

            set_manual_fx_rate(writer, base="USD", as_of=date(2019, 6, 15), rate="71.50")
            l3 = cache.get(as_of, basis="book")
            assert compute_holdings(l3)[0].cost_basis == Decimal("71500.00")

            delete_manual_fx_rate(writer, base="USD", as_of=date(2019, 6, 15))
            l4 = cache.get(as_of, basis="book")
            assert compute_holdings(l4)[0].cost_basis is None
        finally:
            writer.close()
    finally:
        cache.close()


def test_detail_money_custom_snapshot_once_and_edit_foreign_row_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detail money converts with event; custom snapshot converts once; editing a foreign row stays native."""
    from datetime import UTC, datetime

    import chavanni.core.clock as clock_mod

    monkeypatch.setattr(clock_mod, "now_utc", lambda: datetime(2024, 1, 16, 6, 0, tzinfo=UTC))
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(conn)
        _add_fx(conn, "2024-01-15", "80.00")
        _add_fx(conn, "2024-01-16", "81.00")
        ev_id = _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="10",
            price="150",
            amount="1500",
            fees="5",
            detail={"stt": "1.5", "foreign_tax_withheld": "2.25"},
        )
        _add_price(conn, instrument_id=inst, as_of="2024-01-15", price="150")

        # Custom foreign asset with a statement snapshot reported_value ($500 for 10 units = $50/unit)
        custom = _add_instrument(
            conn, kind="custom", name="Foreign Bond", ticker="FBOND", isin="US0000000201", currency="USD"
        )
        imp_id = int(
            conn.execute(
                "INSERT INTO import_files (sha256, filename, parser_version, source_kind, status, imported_at) "
                "VALUES ('snap-fx-1', 'stmt.csv', 'v1', 'custom_csv', 'committed', '2024-01-15T00:00:00Z')"
            ).lastrowid
        )
        _add_event(
            conn,
            account_id=acc,
            instrument_id=custom,
            event_type="OPENING_LOT",
            trade_date="2024-01-15",
            quantity="10",
            price="0",
            amount="0",
            source_kind="cas_cdsl",
            detail={"opening_balance_only": True, "cost_known": False, "acquired_known": False},
        )
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) "
            "VALUES (?, ?, ?, '2024-01-15', '10', '500', 'cas_cdsl')",
            (imp_id, acc, custom),
        )

    ledger = load_ledger(conn, as_of=date(2024, 1, 15), basis="book")
    ev = next(e for e in ledger.events if e.id == ev_id)
    assert ev.amount == Decimal("120000.00")
    assert ev.fees == Decimal("400.00")
    assert ev.detail["stt"] == "120.000"
    assert ev.detail["foreign_tax_withheld"] == "180.0000"

    # Custom snapshot price must be converted ONCE ($50 * 80 = ₹4,000, NOT ₹320,000!)
    pt = latest_price(ledger, custom, date(2024, 1, 15), max_step_back_days=None, pan=PAN_A, account_id=acc)
    assert pt is not None
    assert pt.price == Decimal("4000.00")
    rec_rows = compute_reconcile(ledger, pan=PAN_A)
    custom_rec = next(r for r in rec_rows if r.instrument_id == custom)
    assert custom_rec.reported_value == Decimal("40000.00")

    def reported(led):
        return next(
            r.reported_value
            for r in compute_reconcile(led, pan=PAN_A)
            if r.instrument_id == custom
        )

    # Tax takes the month-end before the statement, and waits for SBI's rates to reach it.
    assert reported(tax_basis_ledger(ledger)) == Decimal("41390.00")
    _add_fx(conn, "2023-12-29", "79.00")
    ledger = load_ledger(conn, as_of=date(2024, 1, 15), basis="book")
    store = replace(ledger.fx_store, bundled={}, sbi={})
    assert reported(tax_basis_ledger(replace(ledger, fx_store=store, memo={}))) is None
    assert reported(ledger) == Decimal("40000.00")
    assert reported(load_ledger(conn, as_of=date(2024, 1, 15), basis="native")) == Decimal("500")

    # Web API: GET /api/events returns native USD values; PATCH with same values is a no-op!
    sess = create_session(conn, scope="full")
    conn.close()
    with TestClient(create_app(cfg), base_url="https://localhost") as client:
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        evs_resp = client.get("/api/events")
        assert evs_resp.status_code == 200
        row_dto = next(e for e in evs_resp.json() if e["id"] == ev_id)
        assert row_dto["currency"] == "USD"
        assert row_dto["amount"] == "1500.00"
        assert row_dto["price"] == "150.00"
        assert row_dto["fees"] == "5.00"

        patch_resp = client.patch(
            f"/api/events/{ev_id}",
            headers={"Origin": "https://localhost"},
            json={
                "trade_date": row_dto["trade_date"],
                "quantity": row_dto["quantity"],
                "price": row_dto["price"],
                "amount": row_dto["amount"],
                "fees": row_dto["fees"],
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["amount"] == "1500.00"
        assert patch_resp.json()["currency"] == "USD"

        # Holding detail price history converts each point at its own date (150 * 80 = 12000.00),
        # while the holding's current valuation on 2024-01-16 uses 2024-01-16's FX rate (81.00).
        det = client.get(f"/api/holdings/{inst}")
        assert det.status_code == 200
        assert det.json()["price_history"][0]["price"] == "12000.00"
        assert det.json()["holding"]["price_date"] == "2024-01-15"
        assert det.json()["holding"]["fx_rate_date"] == "2024-01-16"
        assert det.json()["holding"]["latest_price"] == "12150.00"


def test_currency_consistency_trigger_writes_links_archive_and_legacy_delete(
    tmp_path: Path,
) -> None:
    """Trade and instrument currencies must match across SQL, manual entry, links and archives."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        usd_inst = _add_instrument(conn, name="US Share", ticker="USS", isin="US0000000301", currency="USD")
        inr_inst = _add_instrument(conn, name="IN Share", ticker="INS", isin="INE009A01021", currency="INR")
        epf_inst = _add_instrument(conn, kind="epf", name="EPF", ticker=None, isin=None, currency="INR")

    # 1. SQL trigger rejects mismatched event currency
    with pytest.raises(sqlite3.IntegrityError, match="currency"):
        with write_tx(conn):
            _add_event(
                conn,
                account_id=acc,
                instrument_id=usd_inst,
                event_type="BUY",
                trade_date="2024-01-15",
                quantity="1",
                price="100",
                amount="100",
                currency="INR",
            )

    # 2. SQL trigger rejects changing instrument currency when an event already exists
    with write_tx(conn):
        _add_event(
            conn,
            account_id=acc,
            instrument_id=usd_inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="1",
            price="100",
            amount="100",
            currency="USD",
        )
    with pytest.raises(sqlite3.IntegrityError, match="currency"):
        with write_tx(conn):
            conn.execute("UPDATE instruments SET currency = 'INR' WHERE id = ?", (usd_inst,))

    # 3. Manual entry defaults to INR and refuses mismatch, Indian-only kinds and Indian-only detail
    with pytest.raises(ValueError, match="currency"):
        with write_tx(conn):
            insert_manual_event(
                conn,
                account_id=acc,
                instrument_id=usd_inst,
                event_type="BUY",
                trade_date=date(2024, 1, 15),
                quantity=Decimal("1"),
                price=Decimal("100"),
                amount=Decimal("100"),
                fees=Decimal("0"),
                now="2026-01-01T00:00:00Z",
            )
    with pytest.raises(ValueError, match="employee_amount"):
        with write_tx(conn):
            insert_manual_event(
                conn,
                account_id=acc,
                instrument_id=usd_inst,
                event_type="BUY",
                trade_date=date(2024, 1, 15),
                quantity=Decimal("1"),
                price=Decimal("100"),
                amount=Decimal("100"),
                fees=Decimal("0"),
                currency="USD",
                detail={"employee_amount": "50"},
                now="2026-01-01T00:00:00Z",
            )
    with pytest.raises(ValueError, match="INR"):
        set_indian_listed(conn, usd_inst, True)

    # 4. ISIN link refuses linking instruments with different currencies
    with pytest.raises(CorporateActionError, match="different currencies"):
        draft = parse_draft(
            instrument_id=inr_inst,
            action_kind="ISIN_CHANGE",
            ex_date="2024-06-01",
            new_isin="US0000000301",
        )
        create_action(conn, draft)

    # 5. Archive restore rejects mismatched event/instrument currency
    archive_bytes = export_ledger_archive(conn)
    import io
    import zipfile

    tampered = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zin, zipfile.ZipFile(
        tampered, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "ledger_events.csv":
                raw = raw.replace(b",USD,", b",INR,")
            zout.writestr(info, raw)
    with pytest.raises(IngestionError, match="currency"):
        parse_ledger_export(tampered.getvalue())

    # 6. A legacy mismatched row (bypassed trigger) can still be read without crashing AND deleted!
    with write_tx(conn):
        conn.execute("DROP TRIGGER trg_ledger_events_currency_match")
        legacy_id = _add_event(
            conn,
            account_id=acc,
            instrument_id=usd_inst,
            event_type="BUY",
            trade_date="2024-02-01",
            quantity="2",
            price="5000",
            amount="10000",
            currency="INR",
        )
        # Re-create trigger so deletion runs with the trigger active
        trigger_sql = (
            Path(__file__).resolve().parents[2]
            / "src/chavanni/core/db/migrations/012_currency_consistency.sql"
        ).read_text(encoding="utf-8").split("CREATE TRIGGER trg_instruments_currency_match")[0]
        conn.execute(trigger_sql)
    # load_ledger does not crash and keeps the INR row in rupees without double-converting
    legacy_ledger = load_ledger(conn, as_of=date(2024, 2, 10), basis="book")
    legacy_ev = next(e for e in legacy_ledger.events if e.id == legacy_id)
    assert legacy_ev.amount == Decimal("10000")
    # Deleting/reversing the legacy mismatched row succeeds even with the trigger active
    delete_events(conn, [legacy_id])
    after_del = load_ledger(conn, as_of=date(2024, 2, 10), basis="book")
    assert all(e.id != legacy_id for e in after_del.events)
    # Silence unused variable lint for epf_inst while checking INR-only refusal
    with pytest.raises(ValueError, match="INR"):
        with write_tx(conn):
            conn.execute("UPDATE instruments SET currency = 'USD' WHERE id = ?", (epf_inst,))
            insert_manual_event(
                conn,
                account_id=acc,
                instrument_id=epf_inst,
                event_type="CONTRIBUTION",
                trade_date=date(2024, 1, 15),
                quantity=Decimal("1"),
                price=Decimal("100"),
                amount=Decimal("100"),
                fees=Decimal("0"),
                currency="USD",
                now="2026-01-01T00:00:00Z",
            )
    conn.close()


def test_twr_surfaces_fx_exclusion_on_unrelated_rupee_flow_gap_day(tmp_path: Path) -> None:
    """An unrelated rupee flow on an FX gap day must never leave TWR 'exact' with 0 excluded."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        us_acc = _add_account(conn, institution="E*TRADE", external_id="ET-TWR")
        in_acc = _add_account(conn, institution="Zerodha", external_id="ZR-TWR")
        us_inst = _add_instrument(
            conn, name="US Giant", ticker="USGIANT", isin="US0000000401", currency="USD"
        )
        in_inst = _add_instrument(
            conn, name="Infosys", ticker="INFY", isin="INE009A01021", currency="INR"
        )
        # US holding bought before the Aug 2021 gap (~97% of portfolio)
        _add_event(
            conn,
            account_id=us_acc,
            instrument_id=us_inst,
            event_type="BUY",
            trade_date="2021-07-01",
            quantity="100",
            price="100",
            amount="10000",
            currency="USD",
        )
        _add_price(conn, instrument_id=us_inst, as_of="2021-07-01", price="100", currency="USD")
        _add_price(conn, instrument_id=us_inst, as_of="2021-08-31", price="150", currency="USD")
        # Unrelated rupee Infosys buy right inside the bundled SBI Aug 2021 gap (2021-08-10)
        _add_event(
            conn,
            account_id=in_acc,
            instrument_id=in_inst,
            event_type="BUY",
            trade_date="2021-08-10",
            quantity="10",
            price="1700",
            amount="17000",
            currency="INR",
        )
        _add_price(conn, instrument_id=in_inst, as_of="2021-08-10", price="1700", currency="INR")
        _add_price(conn, instrument_id=in_inst, as_of="2021-08-31", price="1700", currency="INR")

    ledger = load_ledger(conn, as_of=date(2021, 8, 31), basis="book")
    rep = replay_lots(ledger)
    twr_res = twr_and_series(
        ledger,
        date(2021, 7, 1),
        date(2021, 8, 31),
        replay=rep,
    )
    assert us_inst in twr_res.fx_excluded_ids
    assert us_inst in twr_res.fx_missing_dates

    ov = compute_overview(
        ledger,
        conn,
        cfg,
        pan=PAN_A,
        bucket="all",
        period="ALL",
        today=date(2021, 8, 31),
        replay=rep,
    )
    assert ov.twr_excluded_count >= 1
    assert ov.twr_quality.state != "exact"
    assert any(r.code == FX_RATE_MISSING for r in ov.twr_quality.reasons)
    assert any(
        code == FX_RATE_MISSING and count >= 1 and affects_twr
        for code, _label, count, affects_twr in ov.returns_left_out
    )
    conn.close()

    # MCP get_overview must surface the exact same TWR FX exclusion (never report "exact"/0).
    from chavanni.mcp.server import TokenScope, create_ext_read_service

    reads = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp_ov = reads.get_overview(as_of="2021-08-31")
    assert mcp_ov["twr_excluded_count"] >= 1
    assert mcp_ov["twr_quality"]["state"] != "exact"
    assert any(r["code"] == FX_RATE_MISSING for r in mcp_ov["twr_quality"]["reasons"])
    assert any(
        item["code"] == FX_RATE_MISSING and item["count"] >= 1 and item["twr"]
        for item in mcp_ov["returns_left_out"]
    )


def test_mcp_list_events_returns_native_amounts_and_matches_proposal_expected_check(
    tmp_path: Path,
) -> None:
    """MCP list_events returns native amounts, keeps stored cost_known for proposals, and flags FX."""
    from chavanni.core.change_sets import _check_expected_match
    from chavanni.mcp.server import TokenScope, create_ext_read_service

    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        acc_b = _add_account(conn, institution="Schwab", external_id="SC-MCP")
        inst = _add_instrument(
            conn, name="MCP Foreign", ticker="MCPF", isin="US0000000402", currency="USD"
        )
        in_inst = _add_instrument(
            conn, name="Infosys", ticker="INFY", isin="INE009A01021", currency="INR"
        )
        _add_fx(conn, "2024-01-15", "82.00")
        ev_missing = _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2019-06-15",
            quantity="10",
            price="50",
            amount="500",
            currency="USD",
        )
        ev_rated = _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2024-01-15",
            quantity="2",
            price="50",
            amount="100",
            currency="USD",
        )
        # Rupee Infosys buy + matched own transfer: proposal expected check must match list_events!
        _add_event(
            conn,
            account_id=acc,
            instrument_id=in_inst,
            event_type="BUY",
            trade_date="2024-01-10",
            quantity="5",
            price="1500",
            amount="7500",
            currency="INR",
        )
        _add_event(
            conn,
            account_id=acc,
            instrument_id=in_inst,
            event_type="TRANSFER_OUT",
            trade_date="2024-02-10",
            quantity="5",
            price="0",
            amount="0",
            currency="INR",
        )
        ev_in_transfer = _add_event(
            conn,
            account_id=acc_b,
            instrument_id=in_inst,
            event_type="TRANSFER_IN",
            trade_date="2024-02-10",
            quantity="5",
            price="0",
            amount="0",
            currency="INR",
        )

    reads = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    payload = reads.list_events(limit=20)
    by_id = {row["id"]: row for row in payload["rows"]}

    row_missing = by_id[ev_missing]
    assert row_missing["currency"] == "USD"
    assert row_missing["price"] == "50.00"
    assert row_missing["amount"] == "500.00"
    # Stored cost_known stays True so proposal expected-checks match; FX gap is in quality!
    assert row_missing["cost_known"] is True
    assert FX_RATE_MISSING in row_missing["quality_reasons"]
    assert any(r["code"] == FX_RATE_MISSING for r in row_missing["quality"]["reasons"])

    row_rated = by_id[ev_rated]
    assert row_rated["currency"] == "USD"
    assert row_rated["price"] == "50.00"
    assert row_rated["amount"] == "100.00"
    assert row_rated["cost_known"] is True

    # Round-trip check against _check_expected_match for BOTH the rupee TRANSFER_IN and foreign BUY
    for eid in (ev_missing, ev_rated, ev_in_transfer):
        item = by_id[eid]
        db_row = conn.execute("SELECT * FROM ledger_events WHERE id = ?", (eid,)).fetchone()
        expected = {
            "event_type": item["event_type"],
            "trade_date": item["trade_date"],
            "quantity": item["exact_quantity"],
            "price": item["exact_price"],
            "amount": item["exact_amount"],
            "fees": item["exact_fees"],
            "cost_known": item["cost_known"],
            "acquired_on": item["acquired_on"],
        }
        assert _check_expected_match(db_row, expected) == []
    conn.close()


def test_merger_and_demerger_inherit_currency_refuse_mismatch_and_keep_missing_fx(
    tmp_path: Path,
) -> None:
    """Mergers/demergers inherit source currency, refuse cross-currency targets, and keep FX gaps."""
    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        usd_src = _add_instrument(
            conn, name="US Target Co", ticker="USTG", isin="US0000000403", currency="USD"
        )
        inr_existing = _add_instrument(
            conn, name="Indian Co", ticker="INDCO", isin="INE009A01021", currency="INR"
        )
        _add_fx(conn, "2024-01-15", "82.00")
        _add_fx(conn, "2024-06-15", "83.00")
        # 1 share bought with missing FX (2019-06-15) so a 1:2 merger yields < 1 share (cash out).
        _add_event(
            conn,
            account_id=acc,
            instrument_id=usd_src,
            event_type="BUY",
            trade_date="2019-06-15",
            quantity="1",
            price="100",
            amount="100",
            currency="USD",
        )

    # Cross-currency merger into an existing INR instrument must be refused.
    with pytest.raises(CorporateActionError, match="different currencies"):
        bad_draft = parse_draft(
            instrument_id=usd_src,
            action_kind="MERGER",
            ex_date="2024-06-15",
            ratio_num="1",
            ratio_den="2",
            new_isin="INE009A01021",
        )
        create_action(conn, bad_draft)

    # Merging into a brand-new ISIN inherits USD (not INR!).
    ok_draft = parse_draft(
        instrument_id=usd_src,
        action_kind="MERGER",
        ex_date="2024-06-15",
        ratio_num="1",
        ratio_den="2",
        new_isin="US0000000404",
        new_name="US Acquirer Co",
    )
    created = create_action(conn, ok_draft)
    target_row = conn.execute(
        "SELECT id, currency FROM instruments WHERE isin = 'US0000000404'"
    ).fetchone()
    assert target_row is not None
    assert target_row["currency"] == "USD"
    assert created > 0

    # A subsequent USD trade on the newly created target succeeds under the currency trigger,
    # and the 1:2 merger preserves fractional 0.5 USD shares while carrying cost_fx_missing_date!
    with write_tx(conn):
        _add_event(
            conn,
            account_id=acc,
            instrument_id=int(target_row["id"]),
            event_type="BUY",
            trade_date="2024-06-15",
            quantity="2",
            price="200",
            amount="400",
            currency="USD",
        )
        _add_fx(conn, "2024-06-20", "83.00")
        _add_event(
            conn,
            account_id=acc,
            instrument_id=int(target_row["id"]),
            event_type="SELL",
            trade_date="2024-06-20",
            quantity="0.5",
            price="210",
            amount="105",
            currency="USD",
        )

    ledger = load_ledger(conn, as_of=date(2024, 7, 1), basis="book")
    rep = replay_lots(ledger)
    assert len(rep.closed_matches) == 1
    assert rep.closed_matches[0].units == Decimal("0.5")
    assert rep.closed_matches[0].cost_fx_missing_date == date(2019, 6, 15)
    gains = realized_gains(ledger, "2024-25", PAN_A, replay=rep)
    assert any(
        r.instrument_id == int(target_row["id"])
        and r.reasons == (CUSTOM_ASSET_TAX_UNSUPPORTED,)
        and r.actual_cost is None
        for r in gains.incomplete_rows
    )
    # Keep inr_existing referenced for lint clarity
    assert inr_existing > 0
    conn.close()


def test_legacy_mismatched_trade_price_and_archive_roundtrip_after_delete(
    tmp_path: Path,
) -> None:
    """Legacy INR event on a USD share is not double-converted and exports/restores after delete."""
    from chavanni.core.ledger_export import build_export_preview, commit_ledger_export

    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        usd_inst = _add_instrument(
            conn, name="Legacy US", ticker="LEGUS", isin="US0000000405", currency="USD"
        )
        _add_fx(conn, "2024-02-01", "82.63")
        conn.execute("DROP TRIGGER trg_ledger_events_currency_match")
        legacy_id = _add_event(
            conn,
            account_id=acc,
            instrument_id=usd_inst,
            event_type="BUY",
            trade_date="2024-02-01",
            quantity="1",
            price="8000",
            amount="8000",
            currency="INR",
        )
        trigger_sql = (
            Path(__file__).resolve().parents[2]
            / "src/chavanni/core/db/migrations/012_currency_consistency.sql"
        ).read_text(encoding="utf-8").split("CREATE TRIGGER trg_instruments_currency_match")[0]
        conn.execute(trigger_sql)

    # Trade-price fallback must keep the INR trade at ₹8,000, NEVER ₹8,000 * 82.63!
    from chavanni.core.ledger.engine import price_on_status

    ledger = load_ledger(conn, as_of=date(2024, 2, 1), basis="book")
    pt, fx_missing = price_on_status(ledger, usd_inst, date(2024, 2, 1), pan=PAN_A)
    assert pt is not None
    assert fx_missing is None
    assert pt.price == Decimal("8000.00")

    # After reversing/deleting the legacy row, archive export AND restore into a fresh DB succeed!
    delete_events(conn, [legacy_id])
    archive_bytes = export_ledger_archive(conn)
    conn.close()

    fresh_dir = tmp_path / "fresh"
    fresh_cfg = Config.load(data_dir=fresh_dir / "data", config_dir=fresh_dir / "config")
    fresh_cfg.ensure_dirs()
    migrate(fresh_cfg.db_path)
    fresh_conn = connect_rw(fresh_cfg.db_path)
    parsed_archive = parse_ledger_export(archive_bytes)
    preview = build_export_preview(fresh_conn, parsed_archive, archive_bytes, "legacy.zip")
    commit_ledger_export(fresh_conn, preview, parsed_archive)
    # Trigger must be restored and still enforce currency consistency on new live inserts.
    restored_acc = fresh_conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()["id"]
    restored_inst = fresh_conn.execute("SELECT id FROM instruments LIMIT 1").fetchone()["id"]
    with pytest.raises(sqlite3.IntegrityError, match="currency"):
        with write_tx(fresh_conn):
            _add_event(
                fresh_conn,
                account_id=int(restored_acc),
                instrument_id=int(restored_inst),
                event_type="BUY",
                trade_date="2024-03-01",
                quantity="1",
                price="100",
                amount="100",
                currency="INR",
            )
    fresh_conn.close()


def test_moved_foreign_shares_with_missing_fx_report_only_fx_missing(tmp_path: Path) -> None:
    """Moving a share with missing purchase FX must not emit false cost/date/disposal errors."""
    from chavanni.core.ledger.quality import (
        DISPOSAL_VALUE_UNKNOWN,
        event_quality,
    )

    _cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        broker_a = _add_account(conn, institution="E*TRADE", external_id="ET-MV")
        broker_b = _add_account(conn, institution="Schwab", external_id="SC-MV")
        inst = _add_instrument(
            conn, name="Moved US Co", ticker="MVUS", isin="US0000000406", currency="USD"
        )
        _add_fx(conn, "2024-03-10", "83.00")
        _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="BUY",
            trade_date="2019-06-15",
            quantity="10",
            price="50",
            amount="500",
            currency="USD",
        )
        out_id = _add_event(
            conn,
            account_id=broker_a,
            instrument_id=inst,
            event_type="TRANSFER_OUT",
            trade_date="2024-03-10",
            quantity="4",
            price="0",
            amount="0",
            currency="USD",
        )
        in_id = _add_event(
            conn,
            account_id=broker_b,
            instrument_id=inst,
            event_type="TRANSFER_IN",
            trade_date="2024-03-10",
            quantity="4",
            price="0",
            amount="0",
            currency="USD",
        )
        _add_price(conn, instrument_id=inst, as_of="2024-03-10", price="80", currency="USD")

    ledger = load_ledger(conn, as_of=date(2024, 3, 15), basis="book")
    rep = replay_lots(ledger)
    ev_out = next(e for e in ledger.events if e.id == out_id)
    ev_in = next(e for e in ledger.events if e.id == in_id)

    for ev in (ev_out, ev_in):
        eq = event_quality(ledger, ev, replay=rep)
        codes = {r.code for r in eq.reasons}
        assert FX_RATE_MISSING in codes
        assert any("2019-06-15" in r.detail for r in eq.reasons if r.code == FX_RATE_MISSING)
        assert COST_UNKNOWN not in codes
        assert PURCHASE_DATE_UNKNOWN not in codes
        assert DISPOSAL_VALUE_UNKNOWN not in codes

    h = compute_holdings(ledger, rep)[0]
    hq = holding_quality(ledger, h, replay=rep, pan=PAN_A)
    h_codes = {r.code for r in hq.reasons}
    assert FX_RATE_MISSING in h_codes
    assert COST_UNKNOWN not in h_codes
    assert PURCHASE_DATE_UNKNOWN not in h_codes
    assert DISPOSAL_VALUE_UNKNOWN not in h_codes

    # Summary lead sentence must blame missing exchange rates, not entered costs or unknown sales.
    ov = compute_overview(
        ledger,
        conn,
        _cfg,
        pan=PAN_A,
        bucket="all",
        period="ALL",
        today=date(2024, 3, 15),
        replay=rep,
    )
    assert "exchange rate" in ov.lead_sentence.lower()
    assert "until costs are entered" not in ov.lead_sentence
    assert "sale or transfer out" not in ov.lead_sentence
    conn.close()


def test_foreign_dividend_missing_fx_csv_api_and_eur_reason_link(tmp_path: Path) -> None:
    """Missing-FX dividend stays in events/CSV/API with unknown totals; EUR omits USD Settings link."""
    from chavanni.core.analytics.income import export_income_csv
    from chavanni.core.ledger.quality import fx_missing_reason

    eur_reason = fx_missing_reason("EUR", date(2024, 1, 15))
    assert eur_reason.link_path is None
    assert "EUR" in eur_reason.detail

    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        inst = _add_instrument(
            conn, name="US Div Co", ticker="USDIV", isin="US0000000407", currency="USD"
        )
        _add_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="DIVIDEND",
            trade_date="2020-05-31",
            quantity="1",
            price="25",
            amount="25",
            currency="USD",
        )
    ledger = load_ledger(conn, as_of=date(2021, 3, 31), basis="book")
    inc = compute_income(ledger, "2020-21", pan=PAN_A)
    assert len(inc.events) == 1
    assert inc.events[0].amount is None
    assert inc.total_income is None
    assert inc.taxable_dividend is None
    assert inc.total_dividend is None
    assert len(inc.by_instrument) == 1
    assert inc.by_instrument[0].total_amount is None
    # Affected dividend period (P1: Apr 1 - Jun 15) and May 2020 month must be None, NEVER 0.00!
    p1 = next(q for q in inc.dividend_quarters if q.quarter == "P1")
    p2 = next(q for q in inc.dividend_quarters if q.quarter == "P2")
    assert p1.taxable_dividend is None
    assert p1.exempt_dividend is None
    assert p1.total_dividend is None
    assert p2.total_dividend == Decimal("0.00")
    may = next(m for m in inc.monthly_series if m.month_key == "2020-05")
    assert may.taxable_dividend is None
    assert may.total is None
    csv_text = export_income_csv(inc)
    assert "US Div Co" in csv_text
    assert ",unknown,unknown,unknown," in csv_text

    # Tax pack dividends_by_quarter.csv must show unknown for P1, not 0.00
    import io
    import zipfile

    pack_res = build_tax_pack(
        ledger=ledger,
        gains=realized_gains(ledger, "2020-21", PAN_A),
        income=inc,
    )
    with zipfile.ZipFile(io.BytesIO(pack_res.zip_bytes), "r") as zf:
        q_csv = zf.read("dividends_by_quarter.csv").decode("utf-8")
        assert ",unknown,unknown,unknown," in q_csv

    # MCP get_income_summary must NOT crash and must return None for unknown totals/amounts/P1!
    from chavanni.mcp.server import TokenScope, create_ext_read_service

    sess = create_session(conn, scope="full")
    conn.close()

    reads = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp_inc = reads.get_income_summary(fy="2020-21")
    assert mcp_inc["total_income"] is None
    assert mcp_inc["taxable_dividend"] is None
    assert mcp_inc["by_instrument"][0]["total_amount"] is None
    assert mcp_inc["events"][0]["amount"] is None
    mcp_p1 = next(q for q in mcp_inc["dividend_quarters"] if q["quarter"] == "P1")
    assert mcp_p1["taxable_dividend"] is None
    assert mcp_p1["total_dividend"] is None

    with TestClient(create_app(cfg), base_url="https://localhost") as client:
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        resp = client.get("/api/income?fy=2020-21")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_income"] is None
        assert body["taxable_dividend"] is None
        assert body["total_dividend"] is None
        assert len(body["events"]) == 1
        assert body["events"][0]["amount"] is None
        assert len(body["by_instrument"]) == 1
        assert body["by_instrument"][0]["total_amount"] is None
        api_p1 = next(q for q in body["dividend_quarters"] if q["quarter"] == "P1")
        assert api_p1["taxable_dividend"] is None
        assert api_p1["total_dividend"] is None
        api_may = next(m for m in body["monthly_series"] if m["month_key"] == "2020-05")
        assert api_may["taxable_dividend"] is None
        assert api_may["total"] is None


def test_missing_valuation_rate_is_told_apart_from_a_missing_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved price with no rate asks for the rate; no price asks for one, on every surface."""
    from datetime import UTC, datetime

    from chavanni.core import clock as clock_mod

    # Before SBI's archive starts, so only the rate entered below exists (for seven days).
    monkeypatch.setattr(clock_mod, "now_utc", lambda: datetime(2019, 7, 1, 6, 0, tzinfo=UTC))
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        _add_fx(conn, "2019-06-15", "70.00")
        priced = _add_instrument(conn, name="Priced No Rate", ticker="PRNR", isin="US0000000104")
        _add_event(
            conn, account_id=acc, instrument_id=priced, event_type="BUY",
            trade_date="2019-06-15", quantity="10", price="50", amount="500",
        )
        _add_price(conn, instrument_id=priced, as_of="2019-06-28", price="80")

    client = _signed_in(cfg, conn)
    lead = client.get("/api/overview").json()["lead_sentence"]
    assert "exchange rates" in lead and "Sync AMFI" not in lead
    assert "1 holding with no exchange rate is left out" in lead
    assert "with no price" not in lead
    # A saved price with no rate is not "no priced shares".
    (coverage,) = [
        n
        for n in client.get("/api/overview").json()["risk_notes"]
        if n["note_key"].startswith("coverage:")
    ]
    assert coverage["body"].startswith(
        "No share, ETF or fund counted in look-through has a rupee value. "
        "1 held holding has no exchange rate"
    )

    with write_tx(conn):
        unpriced = _add_instrument(conn, name="No Price", ticker="NOPR", isin="US0000000105")
        _add_event(
            conn, account_id=acc, instrument_id=unpriced, event_type="BUY",
            trade_date="2019-06-15", quantity="1", price="50", amount="50",
        )
        neither = _add_instrument(conn, name="Neither", ticker="NONE", isin="US0000000106")
        _add_event(
            conn, account_id=acc, instrument_id=neither, event_type="BUY",
            trade_date="2019-03-01", quantity="1", price="50", amount="50",
        )

    overview = client.get("/api/overview").json()
    assert (overview["unpriced_count"], overview["rate_missing_count"]) == (3, 1)
    assert "no holdings with a value yet" in overview["lead_sentence"]
    assert "2 holdings with no price are left out" in overview["lead_sentence"]
    assert "1 holding with no exchange rate is left out" in overview["lead_sentence"]
    (row,) = overview["allocation_rows"]
    assert (row["unpriced_count"], row["rate_missing_count"]) == (3, 1)
    assert (overview["market_cap_unpriced_count"], overview["market_cap_rate_missing_count"]) == (3, 1)
    # Look-through replaces each general note with its own, which still says what to do.
    look = client.get("/api/analytics/look-through").json()
    left = {u["instrument_id"]: u["reason_detail"] for u in look["uncovered_holdings"]}
    assert left[priced] == (
        "No USD to INR exchange rate is available for 2019-07-01. Enter a rate in Settings. "
        "It is not counted in the base total."
    )
    assert left[unpriced] == (
        "No price stored. Run the US price sync, or enter a price by hand. "
        "It is not counted in the base total."
    )
    coverage_reasons = {r["code"]: r for r in look["coverage_quality"]["reasons"]}
    assert coverage_reasons[FX_RATE_MISSING]["link_path"] == (
        "/settings?tab=system&fx_date=2019-07-01"
    )
    assert coverage_reasons[PRICE_MISSING]["note"].startswith("No price stored. Run the US")
    (coverage,) = [n for n in overview["risk_notes"] if n["note_key"].startswith("coverage:")]
    assert "3 held holdings have no value" in coverage["body"]

    holding = client.get(f"/api/holdings/{priced}").json()["holding"]
    assert holding["native_latest_price"] == "80.00"
    assert holding["fx_missing_date"] == "2019-07-01"
    assert [r["code"] for r in holding["quality"]["reasons"]] == [FX_RATE_MISSING]

    specific = "No price stored. Run the US price sync, or enter a price by hand."
    both = client.get(f"/api/holdings/{neither}").json()
    notes = {r["code"]: r["note"] for r in both["holding"]["quality"]["reasons"]}
    assert notes[PRICE_MISSING].startswith(specific + " 1 item affected")
    assert notes[FX_RATE_MISSING].startswith(
        "No USD to INR exchange rate is available for 2019-03-01. Enter a rate in Settings. 1 item"
    )
    (lot,) = both["lots"]
    lot_reasons = {r["code"]: r for r in lot["quality"]["reasons"]}
    assert lot_reasons[PRICE_MISSING]["note"].startswith(specific)
    assert lot_reasons[PRICE_MISSING]["link_label"] == "Enter price"

    health = client.get("/api/data-health").json()
    assert health["summary"]["rate_missing_count"] == 1
    priced_missing = [i for i in health["items"] if i["code"] == PRICE_MISSING]
    assert {i["explanation"] for i in priced_missing} == {"No price can be used for these units."}
    assert {i["detail"] for i in priced_missing} == {specific}
    rate_items = [i for i in health["items"] if i["code"] == FX_RATE_MISSING]
    # One heading groups them; each keeps its own date and instruction.
    assert {i["explanation"] for i in rate_items} == {
        "No exchange rate is available for this date."
    }
    assert {i["detail"].split("available for ")[1] for i in rate_items} == {
        "2019-03-01. Enter a rate in Settings.",
        "2019-07-01. Enter a rate in Settings.",
    }

    summary = mcp_call(cfg, "get_overview", {})
    assert (summary["unpriced_count"], summary["rate_missing_count"]) == (3, 1)
    mcp_rows = {r["instrument_id"]: r for r in mcp_call(cfg, "get_holdings", {})["rows"]}
    assert mcp_rows[neither]["quality"] == both["holding"]["quality"]


def test_moved_and_sold_shares_waiting_on_a_rate_ask_for_that_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An own transfer keeps the rate note, and its lot and tax row link to the purchase date."""
    from datetime import UTC, datetime

    from chavanni.core import clock as clock_mod

    monkeypatch.setattr(clock_mod, "now_utc", lambda: datetime(2019, 7, 1, 6, 0, tzinfo=UTC))
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        sender = _add_account(conn)
        receiver = _add_account(conn, institution="Schwab", external_id="SW-1")
        moved = _add_instrument(conn, name="Moved", ticker="MOVD", isin="US0000000103")
        _add_event(
            conn, account_id=sender, instrument_id=moved, event_type="BUY",
            trade_date="2019-03-01", quantity="10", price="50", amount="500",
        )
        for account, event_type in ((sender, "TRANSFER_OUT"), (receiver, "TRANSFER_IN")):
            _add_event(
                conn, account_id=account, instrument_id=moved, event_type=event_type,
                trade_date="2019-05-01", quantity="10", price="0", amount="0",
            )
        _add_price(conn, instrument_id=moved, as_of="2019-06-28", price="80")

    client = _signed_in(cfg, conn)
    detail = client.get(f"/api/holdings/{moved}").json()
    note = "Exchange rate missing for USD on 2019-03-01."
    assert detail["holding"]["quality_note"] == note
    (lot,) = detail["lots"]
    assert lot["quality_note"] == note
    # Today's rate is missing too: the lot's cost waits on the purchase date's.
    (rate,) = [r for r in lot["quality"]["reasons"] if r["code"] == FX_RATE_MISSING]
    assert rate["link_path"] == "/settings?tab=system&fx_date=2019-03-01"

    # Sold in a year the tax rules cover: only the 2019 purchase lacks a rate.
    monkeypatch.setattr(clock_mod, "now_utc", lambda: datetime(2024, 10, 1, 6, 0, tzinfo=UTC))
    with write_tx(conn):
        _add_event(
            conn, account_id=receiver, instrument_id=moved, event_type="SELL",
            trade_date="2024-09-02", quantity="10", price="80", amount="800",
        )
    client = _signed_in(cfg, conn)
    ledger = load_ledger(conn, as_of=date(2024, 10, 1))
    gains = client.get(f"/api/gains?fy=2024-25&pan_id={pan_id_for(ledger, PAN_A)}").json()
    (sale,) = gains["incomplete_rows"]
    assert sale["status"] == "needs_fx_rate"
    (rate,) = [r for r in sale["quality"]["reasons"] if r["code"] == FX_RATE_MISSING]
    assert rate["link_label"] == "Enter exchange rate"
    assert rate["link_path"] == "/settings?tab=system&fx_date=2019-03-01"


def test_a_currency_with_no_rate_to_enter_is_never_linked_to_the_rate_form(
    tmp_path: Path,
) -> None:
    """Only dollar rates can be typed in, so euro rows say so and link nowhere."""
    cfg, conn = _make_db(tmp_path)
    with write_tx(conn):
        acc = _add_account(conn)
        held, sold = (
            _add_instrument(
                conn, name=name, ticker=name, isin=isin, currency="EUR", exchange="XETRA"
            )
            for name, isin in (("HELD", "DE0000000101"), ("SOLD", "DE0000000102"))
        )
        for inst in (held, sold):
            _add_event(
                conn, account_id=acc, instrument_id=inst, event_type="BUY",
                trade_date="2024-06-14", quantity="10", price="50", amount="500",
            )
            _add_price(conn, instrument_id=inst, as_of="2026-12-24", price="80")
        _add_event(
            conn, account_id=acc, instrument_id=sold, event_type="SELL",
            trade_date="2026-06-15", quantity="10", price="80", amount="800",
        )

    client = _signed_in(cfg, conn)
    holding = client.get(f"/api/holdings/{held}").json()
    reasons = holding["holding"]["quality"]["reasons"]
    (rate,) = [r for r in reasons if r["code"] == FX_RATE_MISSING]
    assert (rate["link_path"], rate["link_label"]) == (None, None)
    # It waits on two dates' rates, and the note for both still doesn't ask for one.
    assert "only USD rates are supported" in rate["note"]
    (bought,) = holding["events"]
    assert any("only USD rates are supported" in r["note"] for r in bought["quality"]["reasons"])

    ledger = load_ledger(conn, as_of=clock.today_ist())
    pan_id = pan_id_for(ledger, PAN_A)
    pages = [
        holding,
        client.get(f"/api/holdings/{sold}").json(),
        client.get("/api/overview").json(),
        client.get("/api/analytics/look-through").json(),
        client.get(f"/api/gains?fy=2026-27&pan_id={pan_id}").json(),
        client.get("/api/events").json(),
        [i for i in client.get("/api/data-health").json()["items"] if i["code"] == FX_RATE_MISSING],
    ]
    for page in pages:
        said = json.dumps(page)
        assert "fx_rate_missing" in said
        assert "Enter exchange rate" not in said and "fx_date=" not in said
        assert "Enter a rate in Settings" not in said
    assert all(item["link_path"] is None for item in pages[-1])

