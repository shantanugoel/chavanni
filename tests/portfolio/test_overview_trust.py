"""Issue #20: trustworthy Overview day change, benchmark wording, unpriced holdings and alert keys.

All PANs, names, accounts and statements here are made up.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest

from chavanni.core import clock
from chavanni.core.analytics import risk_notes as risk_notes_mod
from chavanni.core.analytics.risk_notes import compute_risk_notes
from chavanni.core.config import Config
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.models import ZERO
from chavanni.core.ledger.settlement import PossibleDoubleCount
from chavanni.core.pans import pan_ids
from chavanni.core.seed_demo import seed_demo_data
from tests.support.app import client_for as _client
from tests.support.app import fresh_db as _setup
from tests.support.app import mcp_call as _mcp

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
TODAY = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)  # 11:30 IST
ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: TODAY)


def _pan(conn: sqlite3.Connection) -> str:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test User', 1, ?)",
            (PAN, TODAY.isoformat()),
        )
    return PAN


def _account(conn: sqlite3.Connection, external_id: str = "ACCT-998877") -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at)
                VALUES ('broker', 'Example Broker', ?, ?, 'single', 'active', ?)
                """,
                (external_id, PAN, TODAY.isoformat()),
            ).lastrowid
        )


def _instrument(
    conn: sqlite3.Connection,
    *,
    kind: str,
    isin: str,
    name: str,
    ticker: str | None = None,
    amfi_code: str | None = None,
    plan_type: str | None = None,
) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO instruments (kind, isin, amfi_code, ticker, name, plan_type, currency)
                VALUES (?, ?, ?, ?, ?, ?, 'INR')
                """,
                (kind, isin, amfi_code, ticker, name, plan_type),
            ).lastrowid
        )


def _event(
    conn: sqlite3.Connection,
    account_id: int,
    instrument_id: int,
    event_type: str,
    trade_date: str,
    quantity: str,
    price: str,
    amount: str,
    *,
    detail: dict[str, object] | None = None,
) -> int:
    dedup = f"{event_type}:{instrument_id}:{trade_date}:{quantity}:{price}:{amount}"
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                    fees, currency, source_kind, dedup_key, occurrence_index, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '0', 'INR', 'manual', ?, 0, ?, ?)
                """,
                (
                    event_type,
                    account_id,
                    instrument_id,
                    trade_date,
                    quantity,
                    price,
                    amount,
                    dedup,
                    json.dumps(detail or {}),
                    TODAY.isoformat(),
                ),
            ).lastrowid
        )


def _price(
    conn: sqlite3.Connection,
    instrument_id: int,
    as_of: str,
    price: str,
    *,
    source: str = "nse_bhavcopy",
    prev_close: str | None = None,
) -> None:
    with write_tx(conn):
        conn.execute(
            """
            INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close, currency)
            VALUES (?, ?, ?, ?, ?, 'INR')
            """,
            (instrument_id, as_of, source, price, prev_close),
        )


def _snapshot(
    conn: sqlite3.Connection,
    *,
    import_file_id: int,
    account_id: int,
    instrument_id: int,
    as_of: str,
    reported_units: str,
    source_kind: str = "cas_cams",
) -> None:
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO statement_snapshots (
                import_file_id, account_id, instrument_id, as_of, reported_units, source_kind
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (import_file_id, account_id, instrument_id, as_of, reported_units, source_kind),
        )


# --------------------------------------------------------------------------------------
# Day change: shares + funds with different latest dates, one-NAV fund, latest-day trades
# --------------------------------------------------------------------------------------


def test_day_change_funds_dates_coverage_and_latest_day_units(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)

    stock_a = _instrument(
        conn, kind="equity", isin="INE040A01034", ticker="HDFCBANK", name="HDFC Bank Ltd"
    )
    stock_b = _instrument(
        conn, kind="equity", isin="INE009A01021", ticker="INFY", name="Infosys Ltd"
    )
    fund_a = _instrument(
        conn,
        kind="mutual_fund",
        isin="INF999Z01AB1",
        amfi_code="999001",
        name="Example Flexi Cap Fund - Direct Growth",
        plan_type="direct",
    )
    fund_b = _instrument(
        conn,
        kind="mutual_fund",
        isin="INF999Z01CD2",
        amfi_code="999002",
        name="Example Large Cap Fund - Direct Growth",
        plan_type="direct",
    )

    # Stock A: 10 old units + 5 bought on the latest day (16 Dec) -> 15 units.
    _event(conn, acc, stock_a, "BUY", "2025-01-01", "10", "100", "1000.00")
    _event(conn, acc, stock_a, "BUY", "2026-12-16", "5", "110", "550.00")
    # Stock B: 10 old units, 4 sold on the latest day -> 6 units.
    _event(conn, acc, stock_b, "BUY", "2025-01-01", "10", "30", "300.00")
    _event(conn, acc, stock_b, "SELL", "2026-12-16", "4", "50", "200.00")
    # Fund A has two distinct NAV dates (14 and 15 Dec), plus a second row on 15 Dec.
    _event(conn, acc, fund_a, "BUY", "2025-01-01", "20", "8", "160.00")
    # Fund B has one NAV date only.
    _event(conn, acc, fund_b, "BUY", "2025-01-01", "10", "40", "400.00")

    # Stock A: (110 - 100) * 15 = 150; previous value 100 * 15 = 1500.
    _price(conn, stock_a, "2026-12-15", "100", prev_close="98")
    _price(conn, stock_a, "2026-12-16", "110", prev_close="100")
    # Stock B: (50 - 40) * 6 = 60; previous value 40 * 6 = 240.
    _price(conn, stock_b, "2026-12-16", "50", prev_close="40")
    # Fund A: latest stored NAV 12 on 15 Dec (from AMFI), last earlier NAV 10 on 14 Dec.
    # Its stored prev_close (11) must not be used, and the same-date row (99) must be skipped.
    _price(conn, fund_a, "2026-12-14", "10", source="amfi_nav")
    _price(conn, fund_a, "2026-12-15", "12", source="amfi_nav", prev_close="11")
    _price(conn, fund_a, "2026-12-15", "99", source="other_nav")
    # Fund B has one NAV date; even a stray prev_close gives it no day change.
    _price(conn, fund_b, "2026-12-15", "50", source="amfi_nav", prev_close="45")

    # Hand-worked expected figures:
    #   day change = 150 + 60 + (12 - 10) * 20 = 150 + 60 + 40 = 250
    #   previous value of exactly those three holdings = 1500 + 240 + 10 * 20 = 1940
    #   percentage = 250 / 1940 * 100 = 12.8866% -> 12.9 to 1 decimal
    # Fund B has no day change, is left out of the base, and its 15 Dec price date is not listed.
    with _client(cfg, conn) as client:
        hs = {h["instrument_id"]: h for h in client.get("/api/holdings").json()}
        assert hs[stock_a]["day_change"] == "150.00"
        assert hs[stock_a]["day_change_pct"] == "10.0"
        assert hs[stock_b]["day_change"] == "60.00"
        assert hs[stock_b]["day_change_pct"] == "25.0"
        assert hs[fund_a]["day_change"] == "40.00"
        assert hs[fund_a]["day_change_pct"] == "20.0"
        assert hs[fund_a]["price_date"] == "2026-12-15"
        assert hs[fund_b]["day_change"] is None
        assert hs[fund_b]["day_change_pct"] is None
        assert hs[fund_b]["price_date"] == "2026-12-15"

        ov = client.get("/api/overview").json()
        assert ov["day_change"] == "250.00"
        assert ov["day_change_pct"] == "12.9"
        assert ov["day_change_holdings_count"] == 3
        assert ov["day_change_dates"] == ["2026-12-15", "2026-12-16"]
        assert ov["holdings_count"] == 4

    with _client(cfg, conn) as client:
        pid = next(p["pan_id"] for p in client.get("/api/meta").json()["pans"] if p["pan"] == PAN)
        mf = client.get(f"/api/overview?pan_id={pid}&bucket=mutual_funds").json()
        assert mf["holdings_count"] == 2
        assert mf["day_change"] == "40.00"
        assert mf["day_change_pct"] == "20.0"
        assert mf["day_change_holdings_count"] == 1
        assert mf["day_change_dates"] == ["2026-12-15"]

    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["day_change"] == "250.00"
    assert mcp_ov["day_change_pct"] == "12.9"
    assert mcp_ov["day_change_holdings_count"] == 3
    assert mcp_ov["day_change_dates"] == ["2026-12-15", "2026-12-16"]
    mcp_mf = _mcp(
        cfg,
        "get_overview",
        {"pan": PAN, "bucket": "mutual_funds", "as_of": "2026-12-16"},
    )
    assert mcp_mf["day_change"] == "40.00"
    assert mcp_mf["day_change_pct"] == "20.0"
    assert mcp_mf["day_change_holdings_count"] == 1
    assert mcp_mf["day_change_dates"] == ["2026-12-15"]
    mcp_h = {h["instrument_id"]: h for h in _mcp(cfg, "get_holdings", {})["rows"]}
    assert mcp_h[fund_a]["day_change"] == "40.00"
    assert mcp_h[fund_a]["day_change_pct"] == "20.0"
    assert mcp_h[fund_b]["day_change"] is None
    conn.close()


def test_fund_day_change_requires_earlier_nav_within_five_calendar_days(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    within = _instrument(
        conn, kind="mutual_fund", isin="INF999Z01AB1", amfi_code="999001",
        name="Five Day Fund - Direct Growth", plan_type="direct",
    )
    too_old = _instrument(
        conn, kind="mutual_fund", isin="INF999Z01CD2", amfi_code="999002",
        name="Six Day Fund - Direct Growth", plan_type="direct",
    )
    for inst in (within, too_old):
        _event(conn, acc, inst, "BUY", "2025-01-01", "10", "10", "100.00")
    # 11 Dec -> 16 Dec is 5 calendar days (shown); 10 Dec -> 16 Dec is 6 (not shown).
    _price(conn, within, "2026-12-11", "10", source="amfi_nav")
    _price(conn, within, "2026-12-16", "12", source="amfi_nav")
    _price(conn, too_old, "2026-12-10", "10", source="amfi_nav")
    _price(conn, too_old, "2026-12-16", "12", source="amfi_nav")

    with _client(cfg, conn) as client:
        hs = {h["instrument_id"]: h for h in client.get("/api/holdings").json()}
        assert hs[within]["day_change"] == "20.00"
        assert hs[within]["day_change_pct"] == "20.0"
        assert hs[too_old]["day_change"] is None
        assert hs[too_old]["day_change_pct"] is None
        ov = client.get("/api/overview").json()
        assert ov["day_change"] == "20.00"
        assert ov["day_change_pct"] == "20.0"
        assert ov["day_change_holdings_count"] == 1
        assert ov["day_change_dates"] == ["2026-12-16"]
    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["day_change"] == "20.00"
    assert mcp_ov["day_change_holdings_count"] == 1
    conn.close()


def test_etf_stored_as_mutual_fund_uses_feed_prev_close_not_older_prices(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    etf = _instrument(
        conn,
        kind="mutual_fund",
        isin="INF204KB14I2",
        ticker="NIFTYBEES",
        name="Nippon India ETF Nifty 50 BeES",
        amfi_code="102885",
        plan_type="direct",
    )
    _event(conn, acc, etf, "BUY", "2025-01-01", "10", "200", "2000.00")
    # (a) Only the latest Bhavcopy row: its prev_close must be used.
    _price(conn, etf, "2026-12-16", "255", source="nse_bhavcopy", prev_close="250")
    h = compute_holdings(load_ledger(conn, as_of=date(2026, 12, 16)))[0]
    assert h.prev_close == Decimal("250")
    assert h.day_change == Decimal("50.00")
    assert h.day_change_pct == Decimal("2.0")

    # (b) An older pre-split Bhavcopy row must not override the feed's split-adjusted prev_close.
    _price(conn, etf, "2026-12-15", "500", source="nse_bhavcopy", prev_close="490")
    h = compute_holdings(load_ledger(conn, as_of=date(2026, 12, 16)))[0]
    assert h.prev_close == Decimal("250")
    assert h.day_change == Decimal("50.00")
    assert h.day_change_pct == Decimal("2.0")

    # (c) Without a feed prev_close, an ETF gets no day change (no older-price fallback).
    _price(conn, etf, "2026-12-16", "255", source="nse_bhavcopy", prev_close=None)
    _price(conn, etf, "2026-12-15", "500", source="nse_bhavcopy", prev_close=None)
    h = compute_holdings(load_ledger(conn, as_of=date(2026, 12, 16)))[0]
    assert h.prev_close is None
    assert h.day_change is None
    assert h.day_change_pct is None
    conn.close()


def test_stock_and_etf_without_feed_prev_close_have_no_day_change(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    stock = _instrument(
        conn, kind="equity", isin="INE040A01034", ticker="HDFCBANK", name="HDFC Bank Ltd"
    )
    etf = _instrument(
        conn, kind="etf", isin="INF204KB17I5", ticker="GOLDBEES", name="Nippon India ETF Gold BeES"
    )
    for inst in (stock, etf):
        _event(conn, acc, inst, "BUY", "2025-01-01", "10", "100", "1000.00")
        # An earlier stored price exists, but the latest row has no feed prev_close.
        _price(conn, inst, "2026-12-15", "100", source="nse_bhavcopy", prev_close="99")
        _price(conn, inst, "2026-12-16", "80", source="yahoo_historical")

    with _client(cfg, conn) as client:
        hs = {h["instrument_id"]: h for h in client.get("/api/holdings").json()}
        for inst in (stock, etf):
            assert hs[inst]["day_change"] is None
            assert hs[inst]["day_change_pct"] is None
        ov = client.get("/api/overview").json()
        assert ov["day_change"] is None
        assert ov["day_change_pct"] is None
        assert ov["day_change_holdings_count"] == 0
        assert ov["day_change_dates"] == []
    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["day_change"] is None
    assert mcp_ov["day_change_holdings_count"] == 0
    conn.close()


# --------------------------------------------------------------------------------------
# Holdings with no price are left out of both invested and gain, with a count
# --------------------------------------------------------------------------------------


def test_unpriced_holding_left_out_of_invested_gain_and_allocation_with_count(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    priced = _instrument(
        conn, kind="equity", isin="INE467B01029", ticker="TCS", name="TCS Ltd"
    )
    unpriced = _instrument(
        conn, kind="equity", isin="INE154A01025", ticker="ITC", name="ITC Ltd"
    )

    _event(conn, acc, priced, "BUY", "2025-01-10", "10", "100", "1000.00")
    _event(conn, acc, unpriced, "BUY", "2025-01-10", "5", "50", "250.00")
    _price(conn, priced, "2026-12-16", "120", prev_close="119")

    with _client(cfg, conn) as client:
        ov = client.get("/api/overview").json()
        assert ov["net_worth"] == "1200.00"
        assert ov["total_invested"] == "1000.00"
        assert ov["total_gain"] == "200.00"
        assert ov["total_gain_pct"] == "20.0"
        assert ov["unpriced_count"] == 1
        assert "1 holding with no price" in ov["lead_sentence"]
        stocks = next(r for r in ov["allocation_rows"] if r["unpriced_count"] == 1)
        assert stocks["cost_basis"] == "1000.00"
        assert stocks["market_value"] == "1200.00"
        assert stocks["unrealized_gain"] == "200.00"
        assert stocks["unrealized_gain_pct"] == "20.0"

        hs = {h["instrument_id"]: h for h in client.get("/api/holdings").json()}
        assert hs[unpriced]["market_value"] is None
        assert hs[unpriced]["cost_basis"] == "250.00"

    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["net_worth"] == "1200.00"
    assert mcp_ov["total_invested"] == "1000.00"
    assert mcp_ov["unrealized_gain"] == "200.00"
    assert mcp_ov["unpriced_count"] == 1
    mcp_h = {h["instrument_id"]: h for h in _mcp(cfg, "get_holdings", {})["rows"]}
    assert mcp_h[unpriced]["market_value"] is None
    assert mcp_h[unpriced]["cost_basis"] == "250.00"
    conn.close()


# --------------------------------------------------------------------------------------
# "vs Nifty 50" in percentage points; alpha gone everywhere it was shown
# --------------------------------------------------------------------------------------


# --------------------------------------------------------------------------------------
# Alert keys: same unchanged problem stays dismissed; new/different/larger reappears
# --------------------------------------------------------------------------------------


def _key(notes: list[Any], prefix: str) -> str:
    return next(n.note_key for n in notes if n.note_key.startswith(prefix))


def _seeded(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg, conn = _setup(tmp_path)
    seed_demo_data(conn)
    # The alert-key tests need a Reconcile mismatch; seed-demo itself has none.
    with write_tx(conn):
        conn.execute(
            "UPDATE statement_snapshots SET reported_units = '999.000' "
            "WHERE id = (SELECT MIN(id) FROM statement_snapshots)"
        )
    return cfg, conn


def _assert_key_has_no_pan_or_account(key: str, ledger: Any) -> None:
    upper = key.upper()
    assert PAN not in upper
    assert "ABCDE1234F" not in upper and "FGHIJ5678K" not in upper
    for acc in ledger.accounts.values():
        assert acc.external_id.upper() not in upper


def test_reconcile_mismatch_key_changes_for_a_different_or_larger_mismatch(tmp_path: Path) -> None:
    cfg, conn = _seeded(tmp_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    ids = pan_ids(conn)
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids)
    key1 = _key(notes, "reconcile:mismatches")
    assert key1 != "reconcile:mismatches"
    _assert_key_has_no_pan_or_account(key1, ledger)
    hidden = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids
    )
    assert not any(n.note_key.startswith("reconcile:mismatches") for n in hidden)

    # A different mismatch appears as a new problem after the first note was dismissed.
    mismatch = next(r for r in compute_reconcile(ledger) if r.status == "mismatch")
    rep = replay_lots(ledger)
    other_lot = next(
        lot
        for lot in rep.open_lots
        if lot.account_id != mismatch.account_id
        and ledger.accounts[lot.account_id].status == "active"
        and ledger.accounts[lot.account_id].kind == "mf_folio"
        and lot.instrument_id != mismatch.instrument_id
        and lot.remaining_units > ZERO
    )
    imp_id = int(
        conn.execute("SELECT id FROM import_files WHERE status = 'committed' LIMIT 1").fetchone()["id"]
    )
    _snapshot(
        conn,
        import_file_id=imp_id,
        account_id=other_lot.account_id,
        instrument_id=other_lot.instrument_id,
        as_of="2026-12-16",
        reported_units="999.0000",
    )
    ledger2 = load_ledger(conn, as_of=date(2026, 12, 16))
    notes2 = compute_risk_notes(
        ledger2, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids
    )
    key2 = _key(notes2, "reconcile:mismatches")
    assert key2 != key1
    _assert_key_has_no_pan_or_account(key2, ledger2)
    conn.close()


def test_double_count_and_regular_plan_keys_track_affected_holdings_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn = _seeded(tmp_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    ids = pan_ids(conn)

    dc1 = PossibleDoubleCount(
        pan=PAN,
        instrument_id=11,
        instrument_name="Reliance Industries Ltd",
        isin="INE002A01018",
        units=Decimal("10.000"),
        depository_event_ids=(101,),
        depository_import_ids=(1,),
        broker_event_ids=(201,),
        depository_accounts=("Example Broker · ACCT-998877",),
        broker_accounts=("Example Broker · ACCT-998877",),
        depository_noun="depository credit",
    )
    monkeypatch.setattr(risk_notes_mod, "find_possible_double_counts", lambda _ledger: [dc1])
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids)
    key1 = _key(notes, "reconcile:double_counts")
    assert key1 != "reconcile:double_counts"
    assert "ACCT-998877" not in key1 and PAN not in key1
    hidden = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids
    )
    assert not any(n.note_key.startswith("reconcile:double_counts") for n in hidden)

    dc2 = dataclasses.replace(dc1, units=Decimal("12.000"))
    monkeypatch.setattr(risk_notes_mod, "find_possible_double_counts", lambda _ledger: [dc2])
    shown = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids
    )
    key2 = _key(shown, "reconcile:double_counts")
    assert key2 != key1

    # Regular plan: same unchanged problem stays dismissed; a new plan reappears.
    def _lt(rows: list[Any]) -> Any:
        total = sum((r.market_value for r in rows), ZERO)
        drag = sum((r.estimated_annual_drag for r in rows), ZERO)
        return SimpleNamespace(
            regular_plan_value=total,
            estimated_annual_commission_drag=drag,
            plan_audit=rows,
            overlap_matrix=[],
            underlying_stocks=[],
        )

    row1 = SimpleNamespace(
        plan_type="regular",
        instrument_id=21,
        market_value=Decimal("100000.00"),
        estimated_annual_drag=Decimal("750.00"),
        units=Decimal("100.0000"),
    )
    lt1 = _lt([row1])
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt1)
    plan_key1 = _key(notes, "plan:regular_drag")
    assert plan_key1 != "plan:regular_drag"
    hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={plan_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt1,
    )
    assert not any(n.note_key.startswith("plan:regular_drag") for n in hidden)

    # A price/NAV move changes value and drag but not the units held: same key, stays dismissed.
    row1_price = SimpleNamespace(
        plan_type="regular",
        instrument_id=21,
        market_value=Decimal("120000.00"),
        estimated_annual_drag=Decimal("900.00"),
        units=Decimal("100.0000"),
    )
    lt_price = _lt([row1_price])
    priced = compute_risk_notes(
        ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt_price
    )
    assert _key(priced, "plan:regular_drag") == plan_key1
    still_hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={plan_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt_price,
    )
    assert not any(n.note_key.startswith("plan:regular_drag") for n in still_hidden)

    # Buying more units brings the note back.
    row1_more = SimpleNamespace(
        plan_type="regular",
        instrument_id=21,
        market_value=Decimal("120000.00"),
        estimated_annual_drag=Decimal("900.00"),
        units=Decimal("160.0000"),
    )
    lt_more = _lt([row1_more])
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={plan_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt_more,
    )
    plan_key_more = _key(shown, "plan:regular_drag")
    assert plan_key_more != plan_key1

    # A new regular fund also gives a new key.
    row2 = SimpleNamespace(
        plan_type="regular",
        instrument_id=22,
        market_value=Decimal("50000.00"),
        estimated_annual_drag=Decimal("375.00"),
        units=Decimal("40.0000"),
    )
    lt2 = _lt([row1, row2])
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={plan_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt2,
    )
    plan_key2 = _key(shown, "plan:regular_drag")
    assert plan_key2 != plan_key1
    assert "ACCT-998877" not in plan_key2

    # If plan_audit has no units field, units come from the holdings for the same instrument.
    row_no_units = SimpleNamespace(
        plan_type="regular",
        instrument_id=23,
        market_value=Decimal("100000.00"),
        estimated_annual_drag=Decimal("750.00"),
    )
    lt_no_units = _lt([row_no_units])
    h7 = [SimpleNamespace(instrument_id=23, units=Decimal("7.0000"))]
    h9 = [SimpleNamespace(instrument_id=23, units=Decimal("9.0000"))]
    key_h7 = _key(
        compute_risk_notes(
            ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt_no_units, holdings_list=h7
        ),
        "plan:regular_drag",
    )
    key_h9 = _key(
        compute_risk_notes(
            ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt_no_units, holdings_list=h9
        ),
        "plan:regular_drag",
    )
    assert key_h7 != key_h9
    conn.close()


def test_regular_plan_note_states_no_cost_and_says_what_has_no_price(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)

    def _regular_fund(isin: str, name: str) -> int:
        fund = _instrument(conn, kind="mutual_fund", isin=isin, name=name, plan_type="regular")
        _event(conn, acc, fund, "BUY", "2025-01-10", "1000", "100", "100000")
        return fund

    def _body() -> str:
        notes = compute_risk_notes(
            load_ledger(conn), cfg, dismissed={}, pan_ids=pan_ids(conn)
        )
        return next(n.body for n in notes if n.note_key.startswith("plan:regular_drag"))

    first = _regular_fund("INF999Z01AB1", "Example Flexi Cap Fund - Regular Growth")
    assert _body() == (
        "1 fund in a Regular plan, with no price yet. "
        "Expense ratios are missing, so the extra cost over Direct isn't known."
    )

    _price(conn, first, "2026-12-15", "100", source="amfi_nav")
    assert _body() == (
        "₹1.00 L in Regular plans. "
        "Expense ratios are missing, so the extra cost over Direct isn't known."
    )

    _regular_fund("INF999Z01CD2", "Example Large Cap Fund - Regular Growth")
    assert _body() == (
        "₹1.00 L in Regular plans. 1 Regular fund has no price, so the total leaves it out. "
        "Expense ratios are missing, so the extra cost over Direct isn't known."
    )

    _regular_fund("INF999Z01EF3", "Example Small Cap Fund - Growth")
    assert "1 more fund doesn't say which plan." in _body()
    conn.close()


def test_regular_plan_note_gives_the_published_extra_cost(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)

    def _regular_fund(isin: str, name: str, ratios: tuple[str, str] | None) -> None:
        fund = _instrument(conn, kind="mutual_fund", isin=isin, name=name, plan_type="regular")
        _event(conn, acc, fund, "BUY", "2025-01-10", "1000", "100", "100000")
        _price(conn, fund, "2026-12-15", "100", source="amfi_nav")
        if ratios:
            with write_tx(conn):
                conn.execute(
                    "INSERT INTO fund_expense_ratios (scheme_code, isin, ter_regular, ter_direct, "
                    "ter_date, fetched_at) VALUES (?, ?, ?, ?, '2026-12-10', '2026-12-14')",
                    (isin, isin, *ratios),
                )

    def _body() -> str:
        ledger = load_ledger(conn, as_of=date(2026, 12, 15))
        notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=pan_ids(conn))
        return next(n.body for n in notes if n.note_key.startswith("plan:regular_drag"))

    _regular_fund("INF999Z01AB1", "Example Level Fund - Regular Growth", ("0.5", "0.5"))
    assert _body() == "₹1.00 L in Regular plans; no extra cost over Direct at published ratios."
    for regular, said in (("0.5003", "under ₹1/yr more than Direct"), ("0.5", "no extra cost over")):
        with write_tx(conn):
            conn.execute("UPDATE fund_expense_ratios SET ter_regular = ?", (regular,))
        assert said in _body()

    _regular_fund("INF999Z01CD2", "Example Flexi Cap Fund - Regular Growth", ("1.2", "0.6"))
    assert _body() == "₹2.00 L in Regular plans; about ₹600/yr more than Direct."

    _regular_fund("INF999Z01EF3", "Example Small Cap Fund - Regular Growth", None)
    assert _body() == "₹3.00 L in Regular plans; about ₹600/yr more than Direct (leaves out 1 fund)."
    conn.close()


def test_headroom_keys_track_count_and_amount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn = _seeded(tmp_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    ids = pan_ids(conn)
    target_pan = sorted(ledger.pans)[0]
    pid = ids[target_pan]
    fy = "2026-27"

    def _report(*, complete: bool, headroom: str = "0", count: int = 0, rows: list[Any] | None = None):
        return SimpleNamespace(
            totals_complete=complete,
            ltcg_112a_headroom=Decimal(headroom),
            excluded_sales_count=count,
            incomplete_rows=rows or [],
            estimate_note=None,
        )

    monkeypatch.setattr(
        risk_notes_mod,
        "realized_gains",
        lambda *_a, **_k: _report(complete=True, headroom="175000.00"),
    )
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids, pan=target_pan)
    key1 = _key(notes, "tax:headroom:")
    assert key1 != f"tax:headroom:{pid}:{fy}"
    assert PAN not in key1
    hidden = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids, pan=target_pan
    )
    assert not any(n.note_key.startswith("tax:headroom:") for n in hidden)

    monkeypatch.setattr(
        risk_notes_mod,
        "realized_gains",
        lambda *_a, **_k: _report(complete=True, headroom="200000.00"),
    )
    shown = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids, pan=target_pan
    )
    key2 = _key(shown, "tax:headroom:")
    assert key2 != key1

    row = SimpleNamespace(
        sell_event_id=101,
        instrument_id=11,
        sell_date=date(2026, 6, 1),
        units=Decimal("5"),
        reasons=("unmatched_disposal",),
    )
    monkeypatch.setattr(
        risk_notes_mod,
        "realized_gains",
        lambda *_a, **_k: _report(complete=False, count=1, rows=[row]),
    )
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids, pan=target_pan)
    unknown_key1 = _key(notes, "tax:headroom_unknown:")
    assert unknown_key1 != f"tax:headroom_unknown:{pid}:{fy}"
    hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={unknown_key1: ("dismiss", None)},
        pan_ids=ids,
        pan=target_pan,
    )
    assert not any(n.note_key.startswith("tax:headroom_unknown:") for n in hidden)

    row2 = SimpleNamespace(
        sell_event_id=102,
        instrument_id=11,
        sell_date=date(2026, 6, 1),
        units=Decimal("6"),
        reasons=("unmatched_disposal",),
    )
    monkeypatch.setattr(
        risk_notes_mod,
        "realized_gains",
        lambda *_a, **_k: _report(complete=False, count=2, rows=[row, row2]),
    )
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={unknown_key1: ("dismiss", None)},
        pan_ids=ids,
        pan=target_pan,
    )
    unknown_key2 = _key(shown, "tax:headroom_unknown:")
    assert unknown_key2 != unknown_key1
    assert PAN not in unknown_key2
    conn.close()


def test_approaching_overlap_concentration_and_stale_keys_track_their_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn = _seeded(tmp_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    ids = pan_ids(conn)
    target_pan = sorted(ledger.pans)[0]

    # Approaching LTCG: same lot (even as days count down) stays dismissed; a new lot appears.
    lot1 = ("Example Fund A", 6, date(2026, 12, 22), None)
    monkeypatch.setattr(
        risk_notes_mod, "has_approaching_ltcg_lot", lambda *_a, **_k: [lot1]
    )
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids, pan=target_pan)
    key1 = _key(notes, "tax:approaching_ltcg:")
    hidden = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids, pan=target_pan
    )
    assert not any(n.note_key.startswith("tax:approaching_ltcg:") for n in hidden)
    monkeypatch.setattr(
        risk_notes_mod,
        "has_approaching_ltcg_lot",
        lambda *_a, **_k: [("Example Fund A", 5, date(2026, 12, 22), None)],
    )
    same = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids, pan=target_pan
    )
    assert not any(n.note_key.startswith("tax:approaching_ltcg:") for n in same)
    monkeypatch.setattr(
        risk_notes_mod,
        "has_approaching_ltcg_lot",
        lambda *_a, **_k: [lot1, ("Example Fund B", 9, date(2026, 12, 25), None)],
    )
    shown = compute_risk_notes(
        ledger, cfg, dismissed={key1: ("dismiss", None)}, pan_ids=ids, pan=target_pan
    )
    assert _key(shown, "tax:approaching_ltcg:") != key1

    def _lt(
        *,
        overlap_pct: Decimal,
        stocks: list[Any] | None = None,
        common_stocks: int = 5,
        second_pair: bool = False,
    ) -> Any:
        pair = SimpleNamespace(
            scheme_a_id=31,
            scheme_b_id=32,
            scheme_a_name="Example Fund A",
            scheme_b_name="Example Fund B",
            overlap_pct=overlap_pct,
            common_stocks=common_stocks,
        )
        matrix = [pair]
        if second_pair:
            matrix.append(
                SimpleNamespace(
                    scheme_a_id=31,
                    scheme_b_id=33,
                    scheme_a_name="Example Fund A",
                    scheme_b_name="Example Fund C",
                    overlap_pct=overlap_pct,
                    common_stocks=common_stocks,
                )
            )
        return SimpleNamespace(
            regular_plan_value=ZERO,
            estimated_annual_commission_drag=ZERO,
            plan_audit=[],
            overlap_matrix=matrix,
            underlying_stocks=stocks or [],
        )

    lt1 = _lt(overlap_pct=Decimal("45.0"))
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt1)
    overlap_key1 = _key(notes, "overlap:high:")
    hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={overlap_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt1,
    )
    assert not any(n.note_key.startswith("overlap:high:") for n in hidden)

    # Same 10-point band even when the percentage and common-stock count move: same key.
    lt_band = _lt(overlap_pct=Decimal("48.5"), common_stocks=8)
    banded = compute_risk_notes(
        ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt_band
    )
    assert _key(banded, "overlap:high:") == overlap_key1
    still_hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={overlap_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt_band,
    )
    assert not any(n.note_key.startswith("overlap:high:") for n in still_hidden)

    # Moving into a higher band reappears.
    lt2 = _lt(overlap_pct=Decimal("55.0"))
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={overlap_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt2,
    )
    assert _key(shown, "overlap:high:") != overlap_key1
    # A new overlapping pair also reappears.
    lt_new_pair = _lt(overlap_pct=Decimal("45.0"), second_pair=True)
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={overlap_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt_new_pair,
    )
    assert _key(shown, "overlap:high:") != overlap_key1

    stock1 = SimpleNamespace(isin="INE040A01034", name="HDFC Bank Ltd", total_pct=Decimal("15.2"))
    lt3 = _lt(overlap_pct=Decimal("45.0"), stocks=[stock1])
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt3)
    conc_key1 = _key(notes, "concentration:")
    hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={conc_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt3,
    )
    assert not any(n.note_key.startswith("concentration:") for n in hidden)

    # Weight moving inside the 5-point band (15-19.99 is band 3) keeps the same key.
    stock_same_band = SimpleNamespace(
        isin="INE040A01034", name="HDFC Bank Ltd", total_pct=Decimal("17.9")
    )
    lt_same_band = _lt(overlap_pct=Decimal("45.0"), stocks=[stock_same_band])
    banded = compute_risk_notes(
        ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=lt_same_band
    )
    assert _key(banded, "concentration:") == conc_key1
    still_hidden = compute_risk_notes(
        ledger,
        cfg,
        dismissed={conc_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt_same_band,
    )
    assert not any(n.note_key.startswith("concentration:") for n in still_hidden)

    # Crossing into the next band (20-24.99 is band 4) reappears.
    stock2 = SimpleNamespace(isin="INE040A01034", name="HDFC Bank Ltd", total_pct=Decimal("20.2"))
    lt4 = _lt(overlap_pct=Decimal("45.0"), stocks=[stock2])
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={conc_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt4,
    )
    assert _key(shown, "concentration:") != conc_key1
    # A new stock above 10% also reappears.
    stock_other = SimpleNamespace(isin="INE009A01021", name="Infosys Ltd", total_pct=Decimal("11.2"))
    lt_new_stock = _lt(overlap_pct=Decimal("45.0"), stocks=[stock1, stock_other])
    shown = compute_risk_notes(
        ledger,
        cfg,
        dismissed={conc_key1: ("dismiss", None)},
        pan_ids=ids,
        lookthrough=lt_new_stock,
    )
    assert _key(shown, "concentration:") != conc_key1

    # Stale statement: unchanged source/date stays dismissed; an older last import reappears.
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids)
    stale_key1 = _key(notes, "stale:")
    assert stale_key1 != "stale:cdsl_dpc9"
    hidden = compute_risk_notes(
        ledger, cfg, dismissed={stale_key1: ("dismiss", None)}, pan_ids=ids
    )
    assert not any(n.note_key.startswith("stale:") for n in hidden)
    older = dataclasses.replace(
        ledger,
        import_latest_dates={
            **ledger.import_latest_dates,
            "cdsl_dpc9": date(2026, 10, 1),
        },
    )
    shown = compute_risk_notes(
        older, cfg, dismissed={stale_key1: ("dismiss", None)}, pan_ids=ids
    )
    assert _key(shown, "stale:") != stale_key1
    for key in (key1, overlap_key1, conc_key1, stale_key1):
        _assert_key_has_no_pan_or_account(key, ledger)
    conn.close()


def test_other_alert_keys_ignore_a_day_passing_and_prices_moving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn = _seeded(tmp_path)
    ledger1 = load_ledger(conn, as_of=date(2026, 12, 16))
    ids = pan_ids(conn)
    dc = PossibleDoubleCount(
        pan=PAN,
        instrument_id=11,
        instrument_name="Reliance Industries Ltd",
        isin="INE002A01018",
        units=Decimal("10.000"),
        depository_event_ids=(101,),
        depository_import_ids=(1,),
        broker_event_ids=(201,),
        depository_accounts=("Example Broker · ACCT-998877",),
        broker_accounts=("Example Broker · ACCT-998877",),
        depository_noun="depository credit",
    )
    monkeypatch.setattr(risk_notes_mod, "find_possible_double_counts", lambda _ledger: [dc])
    prefixes = [
        "reconcile:mismatches",
        "reconcile:double_counts",
        "plan:regular_drag",
        "tax:headroom_unknown",
        "tax:headroom:",
        "tax:approaching_ltcg",
        "concentration:",
        "stale:",
    ]
    keys1 = {
        p: _key(compute_risk_notes(ledger1, cfg, dismissed={}, pan_ids=ids), p)
        for p in prefixes
    }

    # Next day and every latest price 1% higher: unchanged problems keep their keys.
    with write_tx(conn):
        rows = conn.execute(
            "SELECT instrument_id, as_of, source, price FROM prices WHERE as_of = '2026-12-16'"
        ).fetchall()
        for r in rows:
            conn.execute(
                "UPDATE prices SET price = ? WHERE instrument_id = ? AND as_of = ? AND source = ?",
                (str(Decimal(r["price"]) * Decimal("1.01")), r["instrument_id"], r["as_of"], r["source"]),
            )
    ledger2 = load_ledger(conn, as_of=date(2026, 12, 17))
    keys2 = {
        p: _key(compute_risk_notes(ledger2, cfg, dismissed={}, pan_ids=ids), p)
        for p in prefixes
    }
    assert keys2 == keys1
    conn.close()


def test_concentration_alert_from_manual_pan_ticker_or_account_isin_is_dismissable(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        for body in (
            {
                "pan": PAN,
                "account_external_id": "ACCT-998877",
                "kind": "equity",
                "ticker": PAN,
                "name": "My Private Shares",
                "event_type": "BUY",
                "trade_date": "2026-01-05",
                "quantity": "10",
                "price": "100",
                "amount": "1000.00",
            },
            {
                "pan": PAN,
                "account_external_id": "ACCT-998877",
                "kind": "equity",
                "isin": "INE000A01012",
                "ticker": "OTHER",
                "name": "My Other Shares",
                "event_type": "BUY",
                "trade_date": "2026-01-05",
                "quantity": "10",
                "price": "100",
                "amount": "1000.00",
            },
        ):
            r = client.post("/api/manual-events", json=body, headers=ORIGIN)
            assert r.status_code == 200, r.text
            _price(
                conn,
                int(r.json()["instrument_id"]),
                "2026-12-16",
                "120",
                prev_close="115",
            )

        notes = client.get("/api/overview").json()["risk_notes"]
        conc = next(n for n in notes if n["note_key"].startswith("concentration:"))
        key = conc["note_key"]
        assert PAN not in key
        assert "ACCT-998877" not in key
        r = client.post(
            f"/api/notes/{quote(key, safe='')}/dismiss",
            json={"action": "dismiss"},
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text
        after = client.get("/api/overview").json()["risk_notes"]
        assert not any(n["note_key"].startswith("concentration:") for n in after)
    conn.close()


def test_every_alert_key_hashes_typed_pan_and_account_number_and_dismisses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn = _seeded(tmp_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    ids = pan_ids(conn)
    target_pan = sorted(ledger.pans)[0]
    acct = "ACCT-998877"
    typed = f"{PAN} {acct}"

    with _client(cfg, conn) as client:

        def dismiss(key: str, label: str) -> None:
            assert PAN not in key, (label, key)
            assert acct not in key, (label, key)
            r = client.post(
                f"/api/notes/{quote(key, safe='')}/dismiss",
                json={"action": "dismiss"},
                headers=ORIGIN,
            )
            assert r.status_code == 200, (label, key, r.text)
            assert r.json()["note_key"] == key

        # Reconcile mismatch: typed instrument name and account label are not in the key.
        monkeypatch.setattr(
            risk_notes_mod,
            "compute_reconcile",
            lambda *_a, **_k: [
                SimpleNamespace(
                    status="mismatch",
                    account_id=1,
                    instrument_id=2,
                    as_of=date(2026, 12, 16),
                    reported_units=Decimal("5"),
                    computed_units=Decimal("6"),
                    diff_units=Decimal("-1"),
                    instrument_name=typed,
                    account_label=acct,
                )
            ],
        )
        notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids)
        dismiss(_key(notes, "reconcile:mismatches"), "reconcile:mismatches")

        # Double count: typed PAN/account labels are not in the key.
        dc = PossibleDoubleCount(
            pan=PAN,
            instrument_id=11,
            instrument_name=typed,
            isin=acct,
            units=Decimal("10.000"),
            depository_event_ids=(101,),
            depository_import_ids=(1,),
            broker_event_ids=(201,),
            depository_accounts=(acct,),
            broker_accounts=(acct,),
            depository_noun="depository credit",
        )
        monkeypatch.setattr(
            risk_notes_mod, "find_possible_double_counts", lambda _ledger: [dc]
        )
        notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids)
        dismiss(_key(notes, "reconcile:double_counts"), "reconcile:double_counts")

        # Regular plan drag: typed scheme name/ISIN are not in the key.
        plan_lt = SimpleNamespace(
            regular_plan_value=Decimal("100000.00"),
            estimated_annual_commission_drag=Decimal("750.00"),
            plan_audit=[
                SimpleNamespace(
                    plan_type="regular",
                    instrument_id=21,
                    scheme_name=typed,
                    isin=acct,
                    market_value=Decimal("100000.00"),
                    estimated_annual_drag=Decimal("750.00"),
                    units=Decimal("100.0000"),
                )
            ],
            overlap_matrix=[],
            underlying_stocks=[],
        )
        notes = compute_risk_notes(
            ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=plan_lt
        )
        dismiss(_key(notes, "plan:regular_drag"), "plan:regular_drag")

        # Headroom unknown and headroom: typed sale text/label are not in the keys.
        def _gains_report(*, complete: bool, headroom: str, count: int = 0, rows: list[Any] | None = None):
            return SimpleNamespace(
                totals_complete=complete,
                ltcg_112a_headroom=Decimal(headroom),
                excluded_sales_count=count,
                incomplete_rows=rows or [],
                estimate_note=None,
            )

        incomplete = SimpleNamespace(
            sell_event_id=101,
            instrument_id=11,
            sell_date=date(2026, 6, 1),
            units=Decimal("5"),
            reasons=("unmatched_disposal",),
            instrument_name=typed,
            account_label=acct,
            isin=acct,
        )
        monkeypatch.setattr(
            risk_notes_mod,
            "realized_gains",
            lambda *_a, **_k: _gains_report(
                complete=False, headroom="0", count=1, rows=[incomplete]
            ),
        )
        notes = compute_risk_notes(
            ledger, cfg, dismissed={}, pan_ids=ids, pan=target_pan
        )
        dismiss(_key(notes, "tax:headroom_unknown:"), "tax:headroom_unknown")

        labelled_pans = {
            p: dataclasses.replace(info, label=typed) for p, info in ledger.pans.items()
        }
        labelled = dataclasses.replace(ledger, pans=labelled_pans)
        monkeypatch.setattr(
            risk_notes_mod,
            "realized_gains",
            lambda *_a, **_k: _gains_report(complete=True, headroom="175000.00"),
        )
        notes = compute_risk_notes(
            labelled, cfg, dismissed={}, pan_ids=ids, pan=target_pan
        )
        dismiss(_key(notes, "tax:headroom:"), "tax:headroom")

        # Approaching LTCG: typed instrument name is hashed.
        monkeypatch.setattr(
            risk_notes_mod,
            "has_approaching_ltcg_lot",
            lambda *_a, **_k: [(typed, 6, date(2026, 12, 22), None)],
        )
        notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=ids)
        dismiss(_key(notes, "tax:approaching_ltcg:"), "tax:approaching_ltcg")

        # Overlap: typed scheme names are not in the key.
        pair = SimpleNamespace(
            scheme_a_id=31,
            scheme_b_id=32,
            scheme_a_name=PAN,
            scheme_b_name=acct,
            overlap_pct=Decimal("45.0"),
            common_stocks=5,
        )
        overlap_lt = SimpleNamespace(
            regular_plan_value=ZERO,
            estimated_annual_commission_drag=ZERO,
            plan_audit=[],
            overlap_matrix=[pair],
            underlying_stocks=[],
        )
        notes = compute_risk_notes(
            ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=overlap_lt
        )
        dismiss(_key(notes, "overlap:high:"), "overlap:high")

        # Concentration: typed ISIN/ticker/name are hashed.
        stock_a = SimpleNamespace(isin=PAN, name=acct, total_pct=Decimal("20"))
        stock_b = SimpleNamespace(isin=acct, name=PAN, total_pct=Decimal("15"))
        conc_lt = SimpleNamespace(
            regular_plan_value=ZERO,
            estimated_annual_commission_drag=ZERO,
            plan_audit=[],
            overlap_matrix=[],
            underlying_stocks=[stock_a, stock_b],
        )
        notes = compute_risk_notes(
            ledger, cfg, dismissed={}, pan_ids=ids, lookthrough=conc_lt
        )
        dismiss(_key(notes, "concentration:"), "concentration")

        # Stale statement: a typed source kind is hashed.
        typed_stale = dataclasses.replace(
            ledger,
            import_latest_dates={typed: date(2026, 10, 1)},
        )
        notes = compute_risk_notes(typed_stale, cfg, dismissed={}, pan_ids=ids)
        dismiss(_key(notes, "stale:"), "stale")
    conn.close()


def test_holding_with_no_price_and_no_cost_counts_only_as_unpriced(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    priced = _instrument(
        conn, kind="equity", isin="INE467B01029", ticker="TCS", name="TCS Ltd"
    )
    neither = _instrument(
        conn, kind="equity", isin="INE154A01025", ticker="ITC", name="ITC Ltd"
    )
    _event(conn, acc, priced, "BUY", "2025-01-10", "10", "100", "1000.00")
    _event(
        conn,
        acc,
        neither,
        "BUY",
        "2025-01-10",
        "5",
        "50",
        "250.00",
        detail={"cost_known": False, "acquired_known": False},
    )
    _price(conn, priced, "2026-12-16", "120", prev_close="119")

    with _client(cfg, conn) as client:
        ov = client.get("/api/overview").json()
        assert ov["net_worth"] == "1200.00"
        assert ov["total_invested"] == "1000.00"
        assert ov["total_gain"] == "200.00"
        assert ov["cost_unknown_count"] == 0
        assert ov["cost_unknown_value"] is None
        assert ov["unpriced_count"] == 1
        assert "1 holding with no price is left out of invested and gain." in ov["lead_sentence"]
        assert "unknown cost" not in ov["lead_sentence"]
        assert "₹0" not in ov["lead_sentence"]
        stocks = next(r for r in ov["allocation_rows"] if r["unpriced_count"] == 1)
        assert stocks["cost_basis"] == "1000.00"
        assert stocks["market_value"] == "1200.00"
        assert stocks["unrealized_gain"] == "200.00"
        assert stocks["cost_unknown_count"] == 0
        assert stocks["cost_unknown_value"] is None
        assert stocks["unpriced_count"] == 1

    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["cost_unknown_count"] == 0
    assert mcp_ov["cost_unknown_value"] is None
    assert mcp_ov["unpriced_count"] == 1
    conn.close()


def test_all_unpriced_row_and_portfolio_report_unavailable_values(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    stock = _instrument(
        conn, kind="equity", isin="INE040A01034", ticker="HDFCBANK", name="HDFC Bank Ltd"
    )
    _event(conn, acc, stock, "BUY", "2025-01-10", "10", "1000", "10000.00")

    with _client(cfg, conn) as client:
        ov = client.get("/api/overview").json()
        assert ov["net_worth"] is None
        assert ov["total_invested"] is None
        assert ov["total_gain"] is None
        assert ov["total_gain_pct"] is None
        assert ov["cost_unknown_count"] == 0
        assert ov["cost_unknown_value"] is None
        assert ov["unpriced_count"] == 1
        assert "1 holding with no price is left out of invested and gain." in ov["lead_sentence"]
        assert "unknown cost" not in ov["lead_sentence"]
        assert len(ov["allocation_rows"]) == 1
        row = ov["allocation_rows"][0]
        assert row["cost_basis"] is None
        assert row["market_value"] is None
        assert row["pct"] is None
        assert row["day_change"] is None
        assert row["unrealized_gain"] is None
        assert row["unrealized_gain_pct"] is None
        assert row["cost_unknown_count"] == 0
        assert row["cost_unknown_value"] is None
        assert row["unpriced_count"] == 1
        assert not any(s["value"] == "0.00" for s in ov["asset_mix"])

    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["net_worth"] is None
    assert mcp_ov["total_invested"] is None
    assert mcp_ov["unrealized_gain"] is None
    assert mcp_ov["cost_unknown_count"] == 0
    assert mcp_ov["unpriced_count"] == 1
    conn.close()


def test_priced_unknown_cost_count_and_value_exclude_unpriced_holdings(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    priced_unknown = _instrument(
        conn, kind="equity", isin="INE009A01021", ticker="INFY", name="Infosys Ltd"
    )
    unpriced_unknown = _instrument(
        conn, kind="equity", isin="INE467B01029", ticker="TCS", name="TCS Ltd"
    )
    unpriced_known = _instrument(
        conn, kind="equity", isin="INE154A01025", ticker="ITC", name="ITC Ltd"
    )
    _event(
        conn,
        acc,
        priced_unknown,
        "BUY",
        "2025-01-10",
        "10",
        "100",
        "1000.00",
        detail={"cost_known": False, "acquired_known": False},
    )
    _event(
        conn,
        acc,
        unpriced_unknown,
        "BUY",
        "2025-01-10",
        "5",
        "50",
        "250.00",
        detail={"cost_known": False, "acquired_known": False},
    )
    _event(conn, acc, unpriced_known, "BUY", "2025-01-10", "2", "100", "200.00")
    _price(conn, priced_unknown, "2026-12-16", "120", prev_close="119")

    with _client(cfg, conn) as client:
        ov = client.get("/api/overview").json()
        assert ov["cost_unknown_count"] == 1
        assert ov["cost_unknown_value"] == "1200.00"
        assert ov["unpriced_count"] == 2
        assert ov["total_invested"] is None
        assert ov["total_gain"] is None
        assert (
            "1 holding with an unknown cost is left out of invested, gain and XIRR."
            in ov["lead_sentence"]
        )
        assert (
            "2 holdings with no price are left out of invested and gain."
            in ov["lead_sentence"]
        )

    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["cost_unknown_count"] == 1
    assert mcp_ov["cost_unknown_value"] == "1200.00"
    assert mcp_ov["unpriced_count"] == 2
    conn.close()


def test_empty_portfolio_overview_net_worth_matches_between_web_and_mcp(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    _account(conn)
    with _client(cfg, conn) as client:
        ov = client.get("/api/overview").json()
        assert ov["net_worth"] == "0.00"
        assert ov["total_invested"] == "0.00"
    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["net_worth"] == "0.00"
    assert mcp_ov["total_invested"] == "0.00"
    conn.close()


def test_a_sold_gold_bond_saved_as_a_share_is_checked_with_the_other_gold_bonds(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn)
    held = _instrument(conn, kind="sgb", isin="IN0020200088", name="SGB MAY 2028")
    sold = _instrument(conn, kind="equity", isin="IN0020150085", name="SGB 2015-I")
    _event(conn, acc, held, "BUY", "2025-01-01", "1", "7000", "7000.00")
    _event(conn, acc, sold, "BUY", "2025-01-01", "5", "7000", "35000.00")
    _event(conn, acc, sold, "SELL", "2026-02-01", "5", "9000", "45000.00")
    _price(conn, held, "2026-12-16", "9000")
    with write_tx(conn):
        file_id = int(
            conn.execute(
                "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at) "
                "VALUES ('made-up', 'statement.csv', '1', 'cas_cdsl', ?)",
                (TODAY.isoformat(),),
            ).lastrowid
        )
    _snapshot(
        conn,
        import_file_id=file_id,
        account_id=acc,
        instrument_id=sold,
        as_of="2026-12-01",
        reported_units="5",
    )
    with _client(cfg, conn) as client:
        rows = client.get("/api/overview").json()["allocation_rows"]
    conn.close()
    gold = next(r for r in rows if r["label"] == "Gold & SGB")
    assert "units_mismatch" in {r["code"] for r in gold["quality"]["reasons"]}
