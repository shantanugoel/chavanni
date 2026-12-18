"""Issue #19: look-through coverage, ETF look-through and single-stock warning.

All PANs, names and numbers here are made up.
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.lookthrough import compute_look_through
from chavanni.core.analytics.risk_notes import compute_risk_notes
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.pans import pan_ids
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN_A = "QQQQQ1111Q"  # allow-listed made-up sample PAN
PAN_B = "WWWWW1234W"  # allow-listed made-up sample PAN
TODAY = date(2026, 12, 15)
ORIGIN = {"Origin": "https://localhost"}

HDFC = "INE040A01034"
INFY = "INE009A01021"
RELIANCE = "INE002A01018"
TCS = "INE467B01029"
ITC = "INE154A01025"
CO = "INE000A01001"
NEWCO = "INE000A01002"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _client(cfg: Config, conn: sqlite3.Connection) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _mcp(cfg: Config, tool: str, args: dict[str, Any]) -> Any:
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    return sc.get("result", sc)


def _pan(conn: sqlite3.Connection, pan: str = PAN_A, label: str = "Sample") -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
            (pan, label, 1 if pan == PAN_A else 0, TODAY.isoformat()),
        )


def _account(
    conn: sqlite3.Connection,
    pan: str = PAN_A,
    external_id: str = "ACC-1",
    *,
    kind: str = "broker",
    institution: str = "Sample Broker",
) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
                "VALUES (?, ?, ?, ?, 'single', 'active', ?)",
                (kind, institution, external_id, pan, TODAY.isoformat()),
            ).lastrowid
        )


def _inst(
    conn: sqlite3.Connection,
    *,
    kind: str = "equity",
    isin: str | None = "INE000A01001",
    name: str = "Sample Share",
    ticker: str | None = None,
    amfi_code: str | None = None,
    category: str | None = None,
    sub_category: str | None = None,
) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, ticker, name, category, sub_category, currency) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'INR')",
                (kind, isin, amfi_code, ticker, name, category, sub_category),
            ).lastrowid
        )


_DEDUP = 0


def _event(
    conn: sqlite3.Connection,
    acc: int,
    inst: int,
    qty: str,
    price: str | None = None,
    *,
    event_type: str = "BUY",
    on: str = "2025-01-10",
    amount: str | None = None,
) -> None:
    global _DEDUP
    _DEDUP += 1
    px = price or "0"
    amt = amount or str(Decimal(qty) * Decimal(px))
    with write_tx(conn):
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, currency, source_kind, dedup_key, occurrence_index, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '0', 'INR', 'manual', ?, 0, '{}', ?)",
            (event_type, acc, inst, on, qty, px, amt, f"k-{_DEDUP}", f"{TODAY.isoformat()}T00:00:00+00:00"),
        )


def _price(conn: sqlite3.Connection, inst: int, px: str, on: date = TODAY) -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
            "VALUES (?, ?, ?, ?, NULL, 'INR')",
            (inst, on.isoformat(), "nse_bhavcopy", px),
        )


def _disclosure(
    conn: sqlite3.Connection,
    scheme_id: int,
    rows: list[tuple[str, str, str]],
    *,
    month: str = "2026-12",
    source: str = "test",
    asset_type: str = "equity",
    hedged: bool = False,
) -> None:
    with write_tx(conn):
        for isin, name, weight in rows:
            conn.execute(
                "INSERT OR REPLACE INTO mf_portfolio_holdings "
                "(scheme_id, month, holding_isin, holding_name, weight, asset_type, sector, market_cap, is_hedged, source) "
                "VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
                (scheme_id, month, isin, name, weight, asset_type, 1 if hedged else 0, source),
            )


def _report(conn: sqlite3.Connection, pan: str | None = PAN_A, bucket: str | None = None):
    ledger = load_ledger(conn, as_of=TODAY)
    if pan is None:
        return compute_look_through(ledger, bucket=bucket)
    return compute_look_through(ledger, pan=pan, bucket=bucket)


def _dec(v: str) -> Decimal:
    return Decimal(v)


def _uncovered_by_name(lt) -> dict[str, Any]:
    return {u.name: u for u in lt.uncovered_holdings}


# ----------------------------------------------------------------------------------------------
# Done when: coverage adds up, uncovered reasons listed, API/MCP/page same numbers
# ----------------------------------------------------------------------------------------------


def test_coverage_adds_up_with_every_uncovered_reason_and_pan_scope(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    stock_acc = _account(conn, external_id="STK-1", kind="demat")
    mf_acc = _account(conn, external_id="MF-1", kind="mf_folio")

    hdfc = _inst(conn, isin=HDFC, name="HDFC Bank Ltd", ticker="HDFCBANK")
    _event(conn, stock_acc, hdfc, "10")
    _price(conn, hdfc, "100")  # 1000 covered

    fund = _inst(
        conn, kind="mutual_fund", isin="INF000A01001", name="Sample Flexi Cap Fund - Direct Growth",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    _event(conn, mf_acc, fund, "10")
    _price(conn, fund, "100")  # 1000 covered: 60% HDFC, 30% INFY, 10% not in shares
    _disclosure(conn, fund, [(HDFC, "HDFC Bank Ltd", "60"), (INFY, "Infosys Ltd", "30")])

    gold = _inst(
        conn, kind="etf", isin="INF000A01002", name="Sample Gold ETF", ticker="GOLDBEES",
        category="Exchange Traded Funds (ETFs)", sub_category="Gold ETF",
    )
    _event(conn, stock_acc, gold, "10")
    _price(conn, gold, "50")  # 500 uncovered not equity (gold)

    debt = _inst(
        conn, kind="etf", isin="INF000A01003", name="Sample Debt ETF", ticker="LIQUIDBEES",
        category="Exchange Traded Funds (ETFs)", sub_category="Debt ETF",
    )
    _event(conn, stock_acc, debt, "10")
    _price(conn, debt, "50")  # 500 uncovered not equity (debt)

    nifty = _inst(
        conn, kind="etf", isin="INF000A01004", name="Sample Nifty BeES", ticker="NIFTYBEES",
        category="Exchange Traded Funds (ETFs)", sub_category="Equity ETF",
    )
    _event(conn, stock_acc, nifty, "10")
    _price(conn, nifty, "100")  # 1000 uncovered no disclosure

    mystery = _inst(
        conn, kind="mutual_fund", isin="INF000A01005", name="Mystery Opportunities Fund",
        category=None, sub_category=None,
    )
    _event(conn, mf_acc, mystery, "10")
    _price(conn, mystery, "100")  # 1000 uncovered unknown class

    stale = _inst(
        conn, kind="mutual_fund", isin="INF000A01006", name="Old Disclosure Fund",
        category="Equity Scheme", sub_category="Large Cap Fund",
    )
    _event(conn, mf_acc, stale, "10")
    _price(conn, stale, "100")  # 1000 uncovered disclosure too old
    _disclosure(conn, stale, [(HDFC, "HDFC Bank Ltd", "80")], month="2026-09")

    bad = _inst(
        conn, kind="mutual_fund", isin="INF000A01007", name="Broken Weights Fund",
        category="Equity Scheme", sub_category="Mid Cap Fund",
    )
    _event(conn, mf_acc, bad, "10")
    _price(conn, bad, "100")  # 1000 uncovered disclosure untrusted
    _disclosure(conn, bad, [(HDFC, "HDFC Bank Ltd", "90"), (INFY, "Infosys Ltd", "30")])

    unpriced = _inst(conn, isin=TCS, name="TCS Ltd", ticker="TCS")
    _event(conn, stock_acc, unpriced, "5")  # no price

    sgb = _inst(conn, kind="sgb", isin="IN0020200153", name="Sovereign Gold Bond", ticker="SGB")
    _event(conn, stock_acc, sgb, "2")
    _price(conn, sgb, "5000")  # outside the look-through base

    lt = _report(conn)
    assert lt.total_value == Decimal("7000.00")
    assert lt.covered_value == Decimal("2000.00")
    assert lt.uncovered_value == Decimal("5000.00")
    assert lt.covered_value + lt.uncovered_value == lt.total_value
    assert lt.coverage_pct == Decimal("28.6")
    assert lt.not_in_shares_value == Decimal("100.00")

    stocks = {u.isin: u for u in lt.underlying_stocks}
    assert set(stocks) == {HDFC, INFY}
    assert stocks[HDFC].direct_value == Decimal("1000.00")
    assert stocks[HDFC].fund_value == Decimal("600.00")
    assert stocks[HDFC].total_value == Decimal("1600.00")
    assert stocks[INFY].fund_value == Decimal("300.00")
    assert sum(u.total_value for u in lt.underlying_stocks) + lt.not_in_shares_value == lt.covered_value

    unc = _uncovered_by_name(lt)
    assert unc["Sample Gold ETF"].reason_code == "not_equity"
    assert unc["Sample Gold ETF"].asset_class == "gold"
    assert unc["Sample Debt ETF"].reason_code == "not_equity"
    assert unc["Sample Debt ETF"].asset_class == "debt"
    assert unc["Sample Nifty BeES"].reason_code == "no_disclosure"
    assert unc["Sample Nifty BeES"].value == Decimal("1000.00")
    assert unc["Mystery Opportunities Fund"].reason_code == "unknown_class"
    assert unc["Old Disclosure Fund"].reason_code == "disclosure_stale"
    assert unc["Old Disclosure Fund"].disclosure_month == "2026-09"
    assert unc["Broken Weights Fund"].reason_code == "disclosure_invalid"
    assert unc["TCS Ltd"].reason_code == "price_missing"
    assert unc["TCS Ltd"].value is None
    assert "Sovereign Gold Bond" not in unc

    assert lt.coverage_quality.state == "incomplete"
    codes = {r.code for r in lt.coverage_quality.reasons}
    assert {"not_equity", "no_disclosure", "unknown_class", "disclosure_stale", "disclosure_invalid", "price_missing"} <= codes
    assert all(u.total_pct <= Decimal("100.0") for u in lt.underlying_stocks)
    assert lt.coverage_pct <= Decimal("100.0")

    with _client(cfg, conn) as client:
        pid = pan_ids(conn)[PAN_A]
        api = client.get(f"/api/analytics/look-through?pan_id={pid}").json()
        assert api["total_value"] == "7000.00"
        assert api["covered_value"] == "2000.00"
        assert api["uncovered_value"] == "5000.00"
        assert api["coverage_pct"] == "28.6"
        assert api["not_in_shares_value"] == "100.00"
        assert api["coverage_quality"]["state"] == "incomplete"
        api_unc = {u["name"]: u for u in api["uncovered_holdings"]}
        assert api_unc["TCS Ltd"]["value"] is None
        assert api_unc["TCS Ltd"]["reason_code"] == "price_missing"
        assert api["base_description"]
        assert "shares" in api["base_description"].lower()
        assert "funds" in api["base_description"].lower()

        mcp = _mcp(cfg, "get_look_through", {"pan": PAN_A})
        for key in (
            "total_value", "covered_value", "uncovered_value", "coverage_pct",
            "not_in_shares_value", "base_description", "coverage_quality",
        ):
            assert mcp[key] == api[key], key
        assert mcp["funds"] == api["funds"]
        assert mcp["uncovered_holdings"] == api["uncovered_holdings"]
        assert mcp["underlying_stocks"] == api["underlying_stocks"]

        ov = client.get(f"/api/overview?pan_id={pid}").json()
        notes = [n for n in ov["risk_notes"] if n["note_key"].startswith("coverage:")]
        assert notes, "coverage warning must appear on Overview notes"
        body = notes[0]["body"]
        assert "₹2,000.00" in body and "₹7,000.00" in body and "28.6%" in body

        # Every scope: bucket filters and as_of.
        stocks = client.get(
            f"/api/analytics/look-through?pan_id={pid}&bucket=stocks"
        ).json()
        assert stocks["total_value"] == "1000.00"
        assert stocks["covered_value"] == "1000.00"
        assert {u["name"] for u in stocks["uncovered_holdings"]} == {"TCS Ltd"}
        mfs = client.get(
            f"/api/analytics/look-through?pan_id={pid}&bucket=mutual_funds"
        ).json()
        assert mfs["total_value"] == "4000.00"
        assert mfs["covered_value"] == "1000.00"
        assert mfs["uncovered_value"] == "3000.00"
        prior = client.get(
            f"/api/analytics/look-through?pan_id={pid}&as_of=2026-12-14"
        ).json()
        assert prior["total_value"] is None
        assert prior["coverage_quality"]["state"] == "unknown"
        assert all(u["value"] is None for u in prior["uncovered_holdings"])
        mcp_prior = _mcp(
            cfg, "get_look_through", {"pan": PAN_A, "as_of": "2026-12-14"}
        )
        assert mcp_prior["total_value"] is None
        assert mcp_prior["coverage_quality"] == prior["coverage_quality"]
    conn.close()


# ----------------------------------------------------------------------------------------------
# Done when: NIFTYBEES alone never triggers a single-stock warning
# ----------------------------------------------------------------------------------------------


def test_niftybees_alone_never_triggers_single_stock_warning(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn, external_id="ACC-1")
    etf = _inst(
        conn, kind="etf", isin="INF204KB14I2", name="Nippon India ETF Nifty 50 BeES",
        ticker="NIFTYBEES", category="Exchange Traded Funds (ETFs)", sub_category="Equity ETF",
    )
    _event(conn, acc, etf, "1000")
    _price(conn, etf, "250")  # 2,50,000

    lt = _report(conn)
    assert lt.underlying_stocks == []
    assert lt.covered_value == Decimal("0.00")
    assert lt.uncovered_value == Decimal("250000.00")
    unc = _uncovered_by_name(lt)
    assert unc["Nippon India ETF Nifty 50 BeES"].reason_code == "no_disclosure"

    notes = compute_risk_notes(
        load_ledger(conn, as_of=TODAY), cfg, dismissed={}, pan_ids=pan_ids(conn), pan=PAN_A
    )
    assert not any(n.note_key.startswith("concentration:") for n in notes)

    # With a disclosure that spreads across many companies, each is a real company below 10%.
    many = [(f"INE000A1{i:04d}", f"Sample Company {i}", "5") for i in range(12)]
    _disclosure(conn, etf, many)
    lt2 = _report(conn)
    assert lt2.covered_value == Decimal("250000.00")
    assert lt2.not_in_shares_value == Decimal("100000.00")
    assert len(lt2.underlying_stocks) == 12
    assert all(u.total_pct < Decimal("10") for u in lt2.underlying_stocks)
    notes2 = compute_risk_notes(
        load_ledger(conn, as_of=TODAY), cfg, dismissed={}, pan_ids=pan_ids(conn), pan=PAN_A
    )
    assert not any(n.note_key.startswith("concentration:") for n in notes2)
    conn.close()


# ----------------------------------------------------------------------------------------------
# Done when: a stock held directly, through an ETF and through a fund is added together
# ----------------------------------------------------------------------------------------------


def test_stock_direct_through_etf_and_fund_added_by_isin_and_no_isin_not_merged(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    stock_acc = _account(conn, external_id="STK-1", kind="demat")
    mf_acc = _account(conn, external_id="MF-1", kind="mf_folio")

    hdfc = _inst(conn, isin=HDFC, name="HDFC Bank Ltd", ticker="HDFCBANK")
    _event(conn, stock_acc, hdfc, "100")
    _price(conn, hdfc, "10")  # 1000 direct
    infy = _inst(conn, isin=INFY, name="Infosys Ltd", ticker="INFY")
    _event(conn, stock_acc, infy, "11")
    _price(conn, infy, "100")  # 1100 direct, so company exposure is 3000

    etf = _inst(
        conn, kind="etf", isin="INF000A02001", name="Sample Bank ETF", ticker="BANKBEES",
        category="Exchange Traded Funds (ETFs)", sub_category="Equity ETF",
    )
    _event(conn, stock_acc, etf, "10")
    _price(conn, etf, "100")  # 1000; 50% HDFC, 50% not in shares
    _disclosure(conn, etf, [(HDFC, "HDFC Bank Ltd", "50")])

    fund = _inst(
        conn, kind="mutual_fund", isin="INF000A02002", name="Sample Flexi Cap Fund - Direct Growth",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    _event(conn, mf_acc, fund, "10")
    _price(conn, fund, "100")  # 1000; 40% HDFC, 60% not in shares
    _disclosure(conn, fund, [(HDFC, "HDFC Bank Ltd", "40")])

    lt = _report(conn)
    assert lt.covered_value == Decimal("4100.00")
    assert len(lt.underlying_stocks) == 2
    row = next(u for u in lt.underlying_stocks if u.isin == HDFC)
    assert row.direct_value == Decimal("1000.00")
    assert row.fund_value == Decimal("900.00")
    assert row.total_value == Decimal("1900.00")
    assert set(row.via_names) == {"Sample Bank ETF", "Sample Flexi Cap Fund - Direct Growth"}
    assert row.total_pct == Decimal("63.3")
    assert sum(u.total_value for u in lt.underlying_stocks) + lt.not_in_shares_value == lt.covered_value

    # The warning and the page use the same percentage and say which base it uses.
    ledger = load_ledger(conn, as_of=TODAY)
    lt2 = compute_look_through(ledger, pan=PAN_A)
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=pan_ids(conn), pan=PAN_A)
    conc = next(n for n in notes if n.note_key.startswith("concentration:"))
    assert f"{row.total_pct}%" in conc.title and f"{row.total_pct}%" in conc.body
    assert "company exposure" in conc.body.lower()
    assert lt2.underlying_stocks[0].total_pct == row.total_pct

    # Two disclosure rows without an ISIN, even with the same name, stay separate rows.
    f1 = _inst(
        conn, kind="mutual_fund", isin="INF000A02003", name="No Isin Fund One",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    f2 = _inst(
        conn, kind="mutual_fund", isin="INF000A02004", name="No Isin Fund Two",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    for fid in (f1, f2):
        _event(conn, mf_acc, fid, "10")
        _price(conn, fid, "100")
        _disclosure(conn, fid, [("", "No Isin Labs Ltd", "100")])
    lt3 = _report(conn)
    missing = [u for u in lt3.underlying_stocks if u.no_isin]
    assert len(missing) == 2
    assert all(u.isin is None and u.name == "No Isin Labs Ltd" for u in missing)
    assert all(u.note and "not merged" in u.note.lower() for u in missing)
    # Same-name rows without ISIN are never combined.
    assert {u.total_value for u in missing} == {Decimal("1000.00")}
    assert sum(u.total_value for u in lt3.underlying_stocks) + lt3.not_in_shares_value == lt3.covered_value
    conn.close()


# ----------------------------------------------------------------------------------------------
# Done when: gold and debt ETFs are not counted as equity
# ----------------------------------------------------------------------------------------------


def test_gold_debt_and_hybrid_funds_not_counted_as_equity(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn, external_id="ACC-1")

    specs = [
        ("Sample Gold ETF", "INF000A03001", "etf", "Exchange Traded Funds (ETFs)", "Gold ETF", "gold", "not_equity"),
        ("Sample Debt ETF", "INF000A03002", "etf", "Exchange Traded Funds (ETFs)", "Debt ETF", "debt", "not_equity"),
        ("Sample Balanced Advantage", "INF000A03003", "mutual_fund", "Hybrid Scheme", "Dynamic Asset Allocation or Balanced Advantage", "hybrid", "not_equity"),
        ("Sample Mystery Fund", "INF000A03004", "mutual_fund", None, None, "unknown", "unknown_class"),
    ]
    for name, isin, kind, cat, sub, _, _ in specs:
        inst = _inst(conn, kind=kind, isin=isin, name=name, category=cat, sub_category=sub)
        _event(conn, acc, inst, "100")
        _price(conn, inst, "100")
        # Even if a disclosure row exists, a non-equity or unknown fund is not opened into stocks.
        _disclosure(conn, inst, [(HDFC, "HDFC Bank Ltd", "60")])

    lt = _report(conn)
    assert lt.underlying_stocks == []
    assert lt.covered_value == Decimal("0.00")
    assert lt.total_value == Decimal("40000.00")
    assert lt.uncovered_value == Decimal("40000.00")
    unc = _uncovered_by_name(lt)
    for name, _, _, _, _, asset_class, reason in specs:
        assert unc[name].asset_class == asset_class, name
        assert unc[name].reason_code == reason, name

    notes = compute_risk_notes(
        load_ledger(conn, as_of=TODAY), cfg, dismissed={}, pan_ids=pan_ids(conn), pan=PAN_A
    )
    assert not any(n.note_key.startswith("concentration:") for n in notes)
    conn.close()


# ----------------------------------------------------------------------------------------------
# Decisions 3, 4 and 6: weights, missing ISIN, unpriced never zero
# ----------------------------------------------------------------------------------------------


def test_disclosure_weights_remainder_and_over_100_rounding(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    mf_acc = _account(conn, external_id="MF-1", kind="mf_folio")

    good = _inst(
        conn, kind="mutual_fund", isin="INF000A04001", name="Good Weights Fund",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    _event(conn, mf_acc, good, "10")
    _price(conn, good, "100")  # 1000
    _disclosure(conn, good, [(HDFC, "HDFC Bank Ltd", "60"), (INFY, "Infosys Ltd", "30")])

    rounding = _inst(
        conn, kind="mutual_fund", isin="INF000A04002", name="Rounding Fund",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    _event(conn, mf_acc, rounding, "10")
    _price(conn, rounding, "100")
    _disclosure(conn, rounding, [(HDFC, "HDFC Bank Ltd", "50.1"), (INFY, "Infosys Ltd", "50.1")])

    broken = _inst(
        conn, kind="mutual_fund", isin="INF000A04003", name="Over 100 Fund",
        category="Equity Scheme", sub_category="Flexi Cap Fund",
    )
    _event(conn, mf_acc, broken, "10")
    _price(conn, broken, "100")
    _disclosure(conn, broken, [(HDFC, "HDFC Bank Ltd", "70"), (INFY, "Infosys Ltd", "40.5")])

    lt = _report(conn)
    funds = {f.name: f for f in lt.funds}
    assert funds["Good Weights Fund"].status == "covered"
    assert funds["Good Weights Fund"].disclosure_month == "2026-12"
    assert funds["Good Weights Fund"].equity_weight_pct == Decimal("90.0")
    assert funds["Good Weights Fund"].not_in_shares_weight_pct == Decimal("10.0")
    assert funds["Good Weights Fund"].not_in_shares_value == Decimal("100.00")
    assert funds["Rounding Fund"].status == "covered"
    assert funds["Over 100 Fund"].status == "uncovered"
    assert funds["Over 100 Fund"].reason_code == "disclosure_invalid"
    unc = _uncovered_by_name(lt)
    assert unc["Over 100 Fund"].value == Decimal("1000.00")
    assert lt.covered_value == Decimal("2000.00")
    assert lt.uncovered_value == Decimal("1000.00")
    assert lt.total_value == Decimal("3000.00")
    assert sum(u.total_value for u in lt.underlying_stocks) + lt.not_in_shares_value == lt.covered_value
    assert all(p <= Decimal("100.0") for p in [u.total_pct for u in lt.underlying_stocks] + [lt.coverage_pct])
    conn.close()


def test_unpriced_holding_never_counted_as_zero_and_quality_marks_incomplete(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _pan(conn)
    acc = _account(conn, external_id="ACC-1")
    priced = _inst(conn, isin=HDFC, name="HDFC Bank Ltd")
    unpriced = _inst(conn, isin=TCS, name="TCS Ltd")
    _event(conn, acc, priced, "10")
    _price(conn, priced, "100")  # 1000
    _event(conn, acc, unpriced, "5")  # no price, cost 250ish

    lt = _report(conn)
    assert lt.total_value == Decimal("1000.00")
    assert lt.covered_value == Decimal("1000.00")
    assert lt.uncovered_value == Decimal("0.00")
    assert lt.covered_value + lt.uncovered_value == lt.total_value
    unc = _uncovered_by_name(lt)
    assert unc["TCS Ltd"].value is None
    assert unc["TCS Ltd"].reason_code == "price_missing"
    assert lt.coverage_quality.state == "incomplete"
    price_reason = next(r for r in lt.coverage_quality.reasons if r.code == "price_missing")
    assert price_reason.count == 1 and price_reason.value is None

    with _client(cfg, conn) as client:
        pid = pan_ids(conn)[PAN_A]
        api = client.get(f"/api/analytics/look-through?pan_id={pid}").json()
        assert api["total_value"] == "1000.00"
        assert api["coverage_quality"]["state"] == "incomplete"
        api_unc = {u["name"]: u for u in api["uncovered_holdings"]}
        assert api_unc["TCS Ltd"]["value"] is None
        reason = next(r for r in api["coverage_quality"]["reasons"] if r["code"] == "price_missing")
        assert reason["value"] is None and reason["value_unknown"] is True
        mcp = _mcp(cfg, "get_look_through", {"pan": PAN_A})
        assert mcp["total_value"] == api["total_value"]
        assert mcp["coverage_quality"] == api["coverage_quality"]

    # All base holdings unpriced: total is unknown (not ₹0).
    conn.execute("DELETE FROM prices")
    lt2 = _report(conn)
    assert lt2.total_value is None
    assert lt2.coverage_pct is None
    assert lt2.coverage_quality.state == "unknown"
    assert all(u.value is None for u in lt2.uncovered_holdings)
    conn.close()


# ----------------------------------------------------------------------------------------------
# Seeded random portfolios and disclosures: invariants, no percentage above 100%, PAN sums
# ----------------------------------------------------------------------------------------------


def test_seeded_random_portfolios_keep_invariants_and_pan_sums(tmp_path: Path) -> None:
    rng = random.Random(190319)
    cfg, conn = _setup(tmp_path)
    _pan(conn, PAN_A, "A")
    _pan(conn, PAN_B, "B")
    accs = {
        (PAN_A, "stk"): _account(conn, PAN_A, "A-STK", kind="demat"),
        (PAN_A, "mf"): _account(conn, PAN_A, "A-MF", kind="mf_folio"),
        (PAN_B, "stk"): _account(conn, PAN_B, "B-STK", kind="demat"),
        (PAN_B, "mf"): _account(conn, PAN_B, "B-MF", kind="mf_folio"),
    }
    next_isin = 5000

    def new_fund(kind: str, category: str | None, sub: str | None, name: str) -> int:
        nonlocal next_isin
        next_isin += 1
        return _inst(
            conn, kind=kind, isin=f"INF000A{next_isin:05d}", name=name,
            category=category, sub_category=sub,
        )

    for iteration in range(8):
        # One instrument per made-up company for this iteration, shared by both PANs so the
        # PAN views and the household view split the same position.
        companies = [
            (f"INE{iteration:02d}{idx:02d}A010{idx:03d}", f"Company {iteration}-{idx}")
            for idx in range(7)
        ]
        company_inst = {
            isin: _inst(conn, isin=isin, name=name, ticker=f"C{iteration}{idx}")
            for idx, (isin, name) in enumerate(companies)
        }
        company_name = dict(companies)
        company_isins = [isin for isin, _ in companies]
        for pan in (PAN_A, PAN_B):
            stock_acc = accs[(pan, "stk")]
            mf_acc = accs[(pan, "mf")]
            # Direct shares, one of them unpriced by chance (the first is always priced).
            for j in range(rng.randint(2, 4)):
                isin = rng.choice(company_isins)
                inst = company_inst[isin]
                qty = Decimal(rng.randint(1, 500)) / Decimal("100")
                px = Decimal(rng.randint(50, 5000)) / Decimal("100")
                _event(conn, stock_acc, inst, str(qty), str(px))
                if j == 0 or rng.random() > 0.15:
                    _price(conn, inst, str(px))
            # Funds and ETFs with different coverage states.
            for j in range(rng.randint(1, 3)):
                kind = rng.choice(["mutual_fund", "etf"])
                state = rng.choice([
                    "equity_fresh", "equity_fresh", "equity_fresh",
                    "equity_stale", "no_disclosure", "bad_weights",
                    "gold", "debt", "unknown", "unpriced",
                ])
                if state == "gold":
                    cat, sub = ("Exchange Traded Funds (ETFs)", "Gold ETF") if kind == "etf" else (
                        "Equity Scheme", "Gold ETF"
                    )
                    inst = new_fund(kind, cat, sub, f"Gold {iteration}-{j}")
                elif state == "debt":
                    cat, sub = ("Exchange Traded Funds (ETFs)", "Debt ETF") if kind == "etf" else (
                        "Debt Scheme", "Liquid Fund"
                    )
                    inst = new_fund(kind, cat, sub, f"Debt {iteration}-{j}")
                elif state == "unknown":
                    inst = new_fund(kind, None, None, f"Unknown {iteration}-{j}")
                else:
                    cat, sub = ("Exchange Traded Funds (ETFs)", "Equity ETF") if kind == "etf" else (
                        "Equity Scheme", "Flexi Cap Fund"
                    )
                    inst = new_fund(kind, cat, sub, f"Equity {iteration}-{j}")
                qty = Decimal(rng.randint(1, 100))
                px = Decimal(rng.randint(500, 5000)) / Decimal("100")
                _event(conn, mf_acc, inst, str(qty), str(px))
                if state != "unpriced":
                    _price(conn, inst, str(px))
                if state in ("equity_fresh", "equity_stale", "bad_weights"):
                    rows = []
                    total_w = Decimal("0")
                    for _k in range(rng.randint(1, 5)):
                        w = Decimal(rng.randint(5, 22))
                        if state == "bad_weights":
                            w = Decimal(rng.randint(25, 45))
                        chosen_isin = rng.choice(company_isins)
                        rows.append((chosen_isin, company_name[chosen_isin], str(w)))
                        total_w += w
                    if state == "bad_weights" and total_w <= Decimal("101"):
                        extra_isin = rng.choice(company_isins)
                        rows.append((extra_isin, company_name[extra_isin], "30"))
                    month = "2025-06" if state == "equity_stale" else "2026-12"
                    _disclosure(conn, inst, rows, month=month)
                    if rng.random() < 0.25:
                        # A row without an ISIN must stay separate, never merged by name.
                        _disclosure(conn, inst, [("", f"No ISIN {iteration}-{j}", "5")], month=month)
                if state == "no_disclosure" and rng.random() < 0.5:
                    # Same fund also creates debt/cash rows in a later stale month? no rows remain.
                    pass

        ledger = load_ledger(conn, as_of=TODAY)
        reports = {
            "A": compute_look_through(ledger, pan=PAN_A),
            "B": compute_look_through(ledger, pan=PAN_B),
            "all": compute_look_through(ledger),
        }
        for label, lt in reports.items():
            assert lt.total_value is not None, label
            assert lt.covered_value + lt.uncovered_value == lt.total_value, label
            assert (
                sum(u.total_value for u in lt.underlying_stocks) + lt.not_in_shares_value
                == lt.covered_value
            ), label
            assert lt.coverage_pct is not None and Decimal("0") <= lt.coverage_pct <= Decimal("100.0")
            for u in lt.underlying_stocks:
                assert Decimal("0") <= u.total_pct <= Decimal("100.0")
                assert Decimal("0") <= u.direct_pct <= Decimal("100.0")
                assert Decimal("0") <= u.fund_pct <= Decimal("100.0")
            for f in lt.funds:
                if f.not_in_shares_weight_pct is not None:
                    assert Decimal("0") <= f.not_in_shares_weight_pct <= Decimal("100")
            for u in lt.uncovered_holdings:
                assert u.value is None or u.value >= Decimal("0")

        # Household values are exactly the sum of the PAN views, to the paisa.
        for field in ("total_value", "covered_value", "uncovered_value", "not_in_shares_value"):
            assert getattr(reports["all"], field) == (
                getattr(reports["A"], field) + getattr(reports["B"], field)
            ), field
        def by_key(lt):
            return {(u.isin, u.no_isin, u.name): u.total_value for u in lt.underlying_stocks}

        a_rows, b_rows, all_rows = by_key(reports["A"]), by_key(reports["B"]), by_key(reports["all"])
        for key in set(a_rows) | set(b_rows):
            assert all_rows.get(key, Decimal("0")) == a_rows.get(key, Decimal("0")) + b_rows.get(key, Decimal("0")), key
        assert set(all_rows) == set(a_rows) | set(b_rows)
    conn.close()
