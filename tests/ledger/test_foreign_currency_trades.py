"""End-to-end tests for recording trades and dividends in another currency (#330)."""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.analytics.overview import compute_overview
from chavanni.core.analytics.returns import (
    dividend_cash_received,
    portfolio_cashflows,
)
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError, compute_dedup_key
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.parsers.standard_statement import parse_standard_statement_dict
from chavanni.core.ingest.pipeline.commit import commit_import
from chavanni.core.ingest.pipeline.preview import preview_statement
from chavanni.core.ingest.pipeline.reread import (
    commit_reread_import,
    reread_import_preview,
)
from chavanni.core.ingest.pipeline.undo import reverse_import
from chavanni.core.ingest.statement_schema import StatementValidationError
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.engine import compute_holdings, load_ledger
from chavanni.core.ledger.quality import FOREIGN_INCOME_TAX_UNSUPPORTED
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.pack import build_tax_pack
from chavanni.mcp.server import TokenScope, create_ext_read_service
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN_A = "ABCDE1234F"


def _make_env(tmp_path: Path):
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


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _add_fx(conn, as_of: str, rate: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO fx_rates (base, quote, as_of, source, rate) "
        "VALUES ('USD', 'INR', ?, 'manual', ?)",
        (as_of, rate),
    )


def _client(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _commit_csv(conn, cfg: Config, raw: bytes, filename: str):
    parsed = parse_chavanni_csv(raw)
    prev = preview_statement(conn, parsed, _sha(raw), filename)
    return commit_import(conn, cfg, prev, raw, confirm_foreign_isin_rupees=True)


def test_inr_dedup_key_unchanged_and_usd_key_distinct() -> None:
    """INR dedup keys stay byte-identical; non-INR rows include currency so they never collide."""
    inr_key = compute_dedup_key(
        event_type="BUY",
        instrument_key="EQUITY:AAPL",
        trade_date=date(2024, 1, 15),
        quantity=Decimal("10"),
        amount=Decimal("1000"),
    )
    inr_explicit = compute_dedup_key(
        event_type="BUY",
        instrument_key="EQUITY:AAPL",
        trade_date=date(2024, 1, 15),
        quantity=Decimal("10"),
        amount=Decimal("1000"),
        currency="INR",
    )
    usd_key = compute_dedup_key(
        event_type="BUY",
        instrument_key="EQUITY:AAPL",
        trade_date=date(2024, 1, 15),
        quantity=Decimal("10"),
        amount=Decimal("1000"),
        currency="USD",
    )
    assert inr_key == inr_explicit
    assert usd_key != inr_key


def test_undo_inr_import_releases_isin_for_usd_reimport_while_live_inr_refuses(
    tmp_path: Path,
) -> None:
    """Blocker 1: live INR rows refuse USD on same ISIN; after undo, USD import succeeds cleanly."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-01-15", "83.00")

    inr_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,BUY,2024-01-15,10,185,1850,0\n"
    ).encode()
    usd_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,BUY,2024-01-15,10,185,1850,0,USD\n"
    ).encode()

    p_inr = parse_chavanni_csv(inr_csv)
    prev_inr = preview_statement(conn, p_inr, _sha(inr_csv), "aapl_inr.csv")
    assert prev_inr.foreign_isin_rupee_confirmation_needed is True
    res_inr = commit_import(
        conn, cfg, prev_inr, inr_csv, confirm_foreign_isin_rupees=True
    )
    assert res_inr.inserted_events == 1

    # While INR rows are live, importing the same ISIN in USD must be refused with a plain message.
    p_usd = parse_chavanni_csv(usd_csv)
    with pytest.raises(IngestionError, match="Remove or undo those INR records first"):
        preview_statement(conn, p_usd, _sha(usd_csv), "aapl_usd.csv")

    # After undoing the INR import, the dead INR row's ISIN is released and USD import succeeds!
    reverse_import(conn, res_inr.import_file_id)
    prev_usd = preview_statement(conn, p_usd, _sha(usd_csv), "aapl_usd.csv")
    assert prev_usd.foreign_isin_rupee_confirmation_needed is False
    assert prev_usd.instrument_questions == []
    assert len(prev_usd.diff_events) == 1
    d = prev_usd.diff_events[0]
    assert d.status == "new"
    assert d.currency == "USD"
    assert d.fx_rate == Decimal("83")
    assert d.fx_date == date(2024, 1, 15)
    assert d.inr_amount == Decimal("153550.00")

    res_usd = commit_import(conn, cfg, prev_usd, usd_csv)
    assert res_usd.inserted_events == 1

    # Verify holdings & undo/reread on the USD import
    ledger = load_ledger(conn, as_of=date(2024, 1, 20), basis="book")
    hs = compute_holdings(ledger)
    assert len(hs) == 1
    assert hs[0].units == Decimal("10")
    assert hs[0].cost_basis == Decimal("153550.00")

    # Read this file again works cleanly for foreign rows
    rr_prev, rr_raw, rr_ctx = reread_import_preview(conn, cfg, res_usd.import_file_id)
    assert rr_prev.diff_events[0].currency == "USD"
    commit_reread_import(conn, cfg, rr_prev, rr_raw, rr_ctx)
    ledger2 = load_ledger(conn, as_of=date(2024, 1, 20), basis="book")
    assert compute_holdings(ledger2)[0].cost_basis == Decimal("153550.00")

    # Undo reverses the USD import cleanly
    undo_res = reverse_import(conn, res_usd.import_file_id)
    assert undo_res.reversed_events == 1
    assert compute_holdings(load_ledger(conn, as_of=date(2024, 1, 20), basis="book")) == []
    conn.close()


def test_manual_entry_usd_bypasses_indian_ticker_match_preserves_edit_and_validates_currency(
    tmp_path: Path,
) -> None:
    """USD manual entry skips #327 Indian ticker 409, saves USD without NSE, and edits/duplicates cleanly."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        # Seed NSE catalogue Infosys row with ticker INFY
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('equity', 'INE009A01021', 'INFY', 'NSE', 'Infosys Ltd', 'INR', '{}')"
        )
        _add_fx(conn, "2024-02-15", "83.00")

    with _client(cfg, conn) as client:
        # 1. INR manual entry for ticker INFY without ISIN still hits 409 ticker_matches_indian_share!
        r_inr = client.post(
            "/api/manual-events",
            headers={"Origin": "https://localhost"},
            json={
                "pan": PAN_A,
                "kind": "equity",
                "ticker": "INFY",
                "name": "Infosys ADR",
                "event_type": "BUY",
                "trade_date": "2024-02-15",
                "quantity": "10",
                "price": "1500",
                "amount": "15000",
                "fees": "0",
            },
        )
        assert r_inr.status_code == 409
        assert r_inr.json()["detail"]["code"] == "ticker_matches_indian_share"

        # 2. USD manual entry for ticker INFY without ISIN bypasses 409 and never sets exchange='NSE'!
        r_usd = client.post(
            "/api/manual-events",
            headers={"Origin": "https://localhost"},
            json={
                "pan": PAN_A,
                "kind": "equity",
                "currency": "USD",
                "ticker": "INFY",
                "name": "Infosys ADR",
                "event_type": "BUY",
                "trade_date": "2024-02-15",
                "quantity": "2.5",
                "price": "18.40",
                "amount": "46.00",
                "fees": "0",
                "account_institution": "E*TRADE",
                "account_external_id": "ET-100",
            },
        )
        assert r_usd.status_code == 200, r_usd.text
        body = r_usd.json()
        inst_id = body["instrument_id"]
        inst_row = conn.execute(
            "SELECT currency, exchange, isin FROM instruments WHERE id = ?", (inst_id,)
        ).fetchone()
        assert inst_row["currency"] == "USD"
        assert inst_row["exchange"] is None
        assert inst_row["isin"] is None

        # 3. Refuse unsupported currency, Indian ISIN in USD, and SGB/EPF in USD
        for bad in (
            {"currency": "EUR", "kind": "equity", "name": "Euro Co"},
            {"currency": "USD", "kind": "equity", "isin": "INE009A01021", "name": "Infosys"},
            {"currency": "USD", "kind": "sgb", "name": "SGB 2024"},
        ):
            r_bad = client.post(
                "/api/manual-events",
                headers={"Origin": "https://localhost"},
                json={
                    "pan": PAN_A,
                    "event_type": "BUY",
                    "trade_date": "2024-02-15",
                    "quantity": "1",
                    "price": "10",
                    "amount": "10",
                    "fees": "0",
                    **bad,
                },
            )
            assert r_bad.status_code == 400

        # 4. HoldingDto exposes currency='USD' and fractional units
        h_resp = client.get(f"/api/holdings/{inst_id}")
        assert h_resp.status_code == 200
        assert h_resp.json()["holding"]["currency"] == "USD"
        assert h_resp.json()["holding"]["units"] == "2.5000"

        # 5. Add a $10 USD dividend with $2 tax withheld, tax date & country, then edit it
        r_div = client.post(
            "/api/manual-events",
            headers={"Origin": "https://localhost"},
            json={
                "pan": PAN_A,
                "kind": "equity",
                "currency": "USD",
                "existing_instrument_id": inst_id,
                "name": "Infosys ADR",
                "ticker": "INFY",
                "event_type": "DIVIDEND",
                "trade_date": "2024-02-15",
                "quantity": "1",
                "price": "1",
                "amount": "10.00",
                "fees": "0",
                "foreign_tax_withheld": "2.00",
                "dividend_tax_date": "2024-02-15",
                "dividend_tax_country": "us",
                "account_id": body["account_id"],
            },
        )
        assert r_div.status_code == 200, r_div.text
        div_id = r_div.json()["event_id"]

        # Tax withheld > gross is refused
        r_bad_div = client.patch(
            f"/api/events/{div_id}",
            headers={"Origin": "https://localhost"},
            json={"amount": "1.50"},
        )
        assert r_bad_div.status_code == 400

        # Editing foreign_tax_withheld keeps currency='USD' and updates native value
        r_edit = client.patch(
            f"/api/events/{div_id}",
            headers={"Origin": "https://localhost"},
            json={"foreign_tax_withheld": "2.50", "dividend_tax_country": "US"},
        )
        assert r_edit.status_code == 200, r_edit.text
        edited = r_edit.json()
        assert edited["currency"] == "USD"
        assert edited["amount"] == "10.00"
        assert edited["foreign_tax_withheld"] == "2.50"
        assert edited["dividend_tax_country"] == "US"
        assert edited["dividend_tax_date"] == "2024-02-15"
    conn.close()


def test_foreign_dividend_cash_received_in_returns_and_left_out_of_tax_totals(
    tmp_path: Path,
) -> None:
    """$10 dividend with $2 withheld counts as $8 in returns, stays out of tax totals, while INR foreign dividends stay counted."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-04-10", "80.00")
        _add_fx(conn, "2024-05-15", "80.00")
        _add_fx(conn, "2024-06-10", "80.00")

    stmt = parse_standard_statement_dict(
        {
            "format": "statement-v1",
            "events": [
                # US share bought in USD + $10 dividend with $2 withheld
                {
                    "account": "ET-DIV",
                    "institution": "E*TRADE",
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": "US0378331005",
                    "ticker": "AAPL",
                    "name": "Apple Inc",
                    "currency": "USD",
                    "event_type": "BUY",
                    "trade_date": "2024-04-10",
                    "quantity": "1",
                    "price": "100",
                    "amount": "100",
                    "fees": "0",
                },
                {
                    "account": "ET-DIV",
                    "institution": "E*TRADE",
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": "US0378331005",
                    "ticker": "AAPL",
                    "name": "Apple Inc",
                    "currency": "USD",
                    "event_type": "DIVIDEND",
                    "trade_date": "2024-05-15",
                    "quantity": "1",
                    "price": "1",
                    "amount": "10",
                    "fees": "0",
                    "foreign_tax_withheld": "2",
                    "dividend_tax_date": "2024-05-15",
                    "dividend_tax_country": "US",
                },
                # Foreign ISIN dividend already recorded in INR: must keep counting as taxable!
                {
                    "account": "ZR-IN",
                    "institution": "Zerodha",
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": "US5949181045",
                    "ticker": "MSFT",
                    "name": "Microsoft (rupee record)",
                    "currency": "INR",
                    "event_type": "DIVIDEND",
                    "trade_date": "2024-07-10",
                    "quantity": "1",
                    "price": "1",
                    "amount": "1000",
                    "fees": "0",
                },
            ],
        }
    )
    raw_div = b"{}"
    prev = preview_statement(conn, stmt, _sha(raw_div), "div_mix.json")
    assert prev.foreign_isin_rupee_confirmation_needed is True
    assert prev.foreign_isin_instruments == ["Microsoft (rupee record) (US5949181045)"]
    commit_import(conn, cfg, prev, raw_div, confirm_foreign_isin_rupees=True)

    ledger = load_ledger(conn, as_of=date(2024, 8, 1), basis="book")
    # 1. Returns use cash received = ($10 - $2) * 80 = ₹640, NOT ₹800!
    usd_div_ev = next(
        e for e in ledger.events if e.event_type == "DIVIDEND" and e.raw_currency == "USD"
    )
    assert usd_div_ev.raw_amount == Decimal("10")
    assert usd_div_ev.raw_detail["foreign_tax_withheld"] == "2"
    assert dividend_cash_received(usd_div_ev) == Decimal("640")

    aapl_id = usd_div_ev.instrument_id
    cfs = portfolio_cashflows(ledger, pan=PAN_A, instrument_id=aapl_id)
    assert (date(2024, 5, 15), Decimal("640")) in cfs

    # Monthly cashflows also use ₹640 outflow for the USD dividend
    ov = compute_overview(
        ledger, conn, cfg, pan=PAN_A, bucket="all", period="ALL", today=date(2024, 8, 1)
    )
    may_cf = next(m for m in ov.monthly_cashflows if m.month_key == "2024-05")
    assert may_cf.outflow == "640.00"

    # 2. Income report: partial INR sum (₹1,000.00 from INR-recorded MSFT), USD dividend left out
    # as "work this out by hand" in P1 (None) while P2 keeps ₹1,000.00!
    inc = compute_income(ledger, "2024-25", pan=PAN_A)
    assert inc.total_income == Decimal("1000.00")
    assert inc.taxable_dividend == Decimal("1000.00")
    assert inc.total_dividend == Decimal("1000.00")
    assert inc.quality.state == "incomplete"
    assert any(r.code == FOREIGN_INCOME_TAX_UNSUPPORTED for r in inc.quality.reasons)
    p1 = next(q for q in inc.dividend_quarters if q.quarter == "P1")
    p2 = next(q for q in inc.dividend_quarters if q.quarter == "P2")
    assert p1.taxable_dividend is None and p1.total_dividend is None
    assert p2.taxable_dividend == Decimal("1000.00")
    usd_row = next(e for e in inc.events if e.currency == "USD")
    assert usd_row.tax_bucket == "manual_foreign_income"
    assert usd_row.rule_section == "Work out by hand"
    assert usd_row.native_amount == Decimal("10.00")
    assert usd_row.foreign_tax_withheld == Decimal("2.00")
    assert usd_row.dividend_tax_country == "US"
    assert usd_row.taxable_amount is None

    # Tax pack marks incomplete and names foreign_income in missing items
    pack = build_tax_pack(
        ledger=ledger,
        gains=realized_gains(ledger, "2024-25", PAN_A),
        income=inc,
    )
    assert pack.complete is False
    assert any(m.kind == "foreign_income" for m in pack.missing)
    csv_text = export_income_csv(inc)
    assert "manual_foreign_income" in csv_text

    # MCP get_income_summary exposes the USD dividend details without crashing
    reads = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp_inc = reads.get_income_summary(fy="2024-25")
    assert mcp_inc["taxable_dividend"] == "1000.00"
    mcp_usd = next(e for e in mcp_inc["events"] if e["currency"] == "USD")
    assert mcp_usd["native_amount"] == "10.00"
    assert mcp_usd["foreign_tax_withheld"] == "2.00"
    assert mcp_usd["dividend_tax_country"] == "US"
    conn.close()


def test_mixed_currency_file_refused_and_dividend_reinvest_refuses_withheld(
    tmp_path: Path,
) -> None:
    """Mixed currencies for one share and withheld tax on DIVIDEND_REINVEST are refused plainly."""
    # Same ISIN mixed currency in one file
    with pytest.raises(StatementValidationError, match="mixes USD and INR"):
        parse_standard_statement_dict(
            {
                "format": "statement-v1",
                "events": [
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "isin": "US0378331005",
                        "ticker": "AAPL",
                        "name": "Apple Inc",
                        "currency": "USD",
                        "event_type": "BUY",
                        "trade_date": "2024-01-15",
                        "quantity": "1",
                        "price": "185",
                        "amount": "185",
                    },
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "isin": "US0378331005",
                        "ticker": "AAPL",
                        "name": "Apple Inc",
                        "currency": "INR",
                        "event_type": "BUY",
                        "trade_date": "2024-01-16",
                        "quantity": "1",
                        "price": "15000",
                        "amount": "15000",
                    },
                ],
            }
        )

    # Same ticker without ISIN mixed currency suggests adding ISINs
    with pytest.raises(StatementValidationError, match="add each share's ISIN"):
        parse_standard_statement_dict(
            {
                "format": "statement-v1",
                "events": [
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "ticker": "INFY",
                        "name": "Infosys",
                        "currency": "INR",
                        "event_type": "BUY",
                        "trade_date": "2024-01-15",
                        "quantity": "1",
                        "price": "1500",
                        "amount": "1500",
                    },
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "ticker": "INFY",
                        "name": "Infosys",
                        "currency": "USD",
                        "event_type": "BUY",
                        "trade_date": "2024-01-16",
                        "quantity": "1",
                        "price": "18",
                        "amount": "18",
                    },
                ],
            }
        )

    # Snapshot currency mismatch against USD event is also refused
    with pytest.raises(StatementValidationError, match="mixes USD and INR"):
        parse_standard_statement_dict(
            {
                "format": "statement-v1",
                "events": [
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "isin": "US0378331005",
                        "ticker": "AAPL",
                        "name": "Apple Inc",
                        "currency": "USD",
                        "event_type": "BUY",
                        "trade_date": "2024-01-15",
                        "quantity": "1",
                        "price": "185",
                        "amount": "185",
                    }
                ],
                "snapshots": [
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "isin": "US0378331005",
                        "ticker": "AAPL",
                        "name": "Apple Inc",
                        "as_of": "2024-01-31",
                        "reported_units": "1",
                        "reported_value": "190",
                    }
                ],
            }
        )

    # Withheld tax on DIVIDEND_REINVEST is refused (Blocker 4)
    with pytest.raises(StatementValidationError, match="apply only to DIVIDEND"):
        parse_standard_statement_dict(
            {
                "format": "statement-v1",
                "events": [
                    {
                        "account": "ET-1",
                        "institution": "E*TRADE",
                        "pan": PAN_A,
                        "kind": "equity",
                        "isin": "US0378331005",
                        "ticker": "AAPL",
                        "name": "Apple Inc",
                        "currency": "USD",
                        "event_type": "DIVIDEND_REINVEST",
                        "trade_date": "2024-01-15",
                        "quantity": "0.05",
                        "price": "200",
                        "amount": "10",
                        "foreign_tax_withheld": "2",
                    }
                ],
            }
        )


def test_same_day_usd_trade_not_speculative_and_fractional_bonus_preserved(
    tmp_path: Path,
) -> None:
    """Foreign shares skip intraday speculative matching, stay out of tax totals, and keep fractional bonus shares."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-05-10", "83.00")

    stmt = parse_standard_statement_dict(
        {
            "format": "statement-v1",
            "events": [
                {
                    "account": "ET-FRAC",
                    "institution": "E*TRADE",
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": "US0378331005",
                    "ticker": "AAPL",
                    "name": "Apple Inc",
                    "currency": "USD",
                    "event_type": "BUY",
                    "trade_date": "2024-05-10",
                    "quantity": "3.5",
                    "price": "180",
                    "amount": "630",
                    "fees": "0",
                },
                {
                    "account": "ET-FRAC",
                    "institution": "E*TRADE",
                    "pan": PAN_A,
                    "kind": "equity",
                    "isin": "US0378331005",
                    "ticker": "AAPL",
                    "name": "Apple Inc",
                    "currency": "USD",
                    "event_type": "SELL",
                    "trade_date": "2024-05-10",
                    "quantity": "1.0",
                    "price": "190",
                    "amount": "190",
                    "fees": "0",
                },
            ],
        }
    )
    raw_sd = b"{}"
    prev = preview_statement(conn, stmt, _sha(raw_sd), "sameday.json")
    commit_import(conn, cfg, prev, raw_sd)

    ledger = load_ledger(conn, as_of=date(2024, 6, 1), basis="book")
    gains = realized_gains(ledger, "2024-25", PAN_A)
    # No speculative intraday match for USD share; sale stays in incomplete_rows ("work out by hand")
    assert gains.speculative_rows == []
    assert gains.rows == []
    assert len(gains.incomplete_rows) == 1
    assert gains.incomplete_rows[0].units == Decimal("1")

    # Remaining 2.5 USD shares receive a 1:2 bonus -> 1.25 fractional bonus shares (total 3.75, NOT 3!)
    inst_id = compute_holdings(ledger)[0].instrument_id
    draft = parse_draft(
        instrument_id=inst_id,
        action_kind="BONUS",
        ex_date="2024-06-15",
        ratio_num="1",
        ratio_den="2",
    )
    create_action(conn, draft)
    after_bonus = load_ledger(conn, as_of=date(2024, 7, 1), basis="book")
    h_after = compute_holdings(after_bonus)[0]
    assert h_after.units == Decimal("3.75")
    conn.close()


def test_csv_template_parses_and_foreign_interest_stays_out_of_tax_totals(
    tmp_path: Path,
) -> None:
    """Bundled Chavanni CSV template parses cleanly and USD interest stays out of tax totals."""
    template_path = (
        Path(__file__).resolve().parents[2]
        / "frontend/src/assets/chavanni_import_template.csv"
    )
    parsed = parse_chavanni_csv(template_path.read_bytes())
    assert any(ev.currency == "USD" and ev.event_type == "BUY" for ev in parsed.events)
    assert any(
        ev.currency == "USD"
        and ev.event_type == "DIVIDEND"
        and ev.detail.get("foreign_tax_withheld") == "2.50"
        and ev.detail.get("dividend_tax_country") == "US"
        for ev in parsed.events
    )

    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-06-15", "83.00")
    stmt = parse_standard_statement_dict(
        {
            "format": "statement-v1",
            "events": [
                {
                    "account": "ET-INT",
                    "institution": "E*TRADE",
                    "pan": PAN_A,
                    "kind": "custom",
                    "name": "US Cash Sweep",
                    "currency": "USD",
                    "event_type": "INTEREST",
                    "trade_date": "2024-06-15",
                    "quantity": "1",
                    "price": "1",
                    "amount": "10",
                }
            ],
        }
    )
    raw_int = b"{}"
    prev = preview_statement(conn, stmt, _sha(raw_int), "usd_int.json")
    commit_import(conn, cfg, prev, raw_int)
    ledger = load_ledger(conn, as_of=date(2024, 7, 1), basis="book")
    inc = compute_income(ledger, "2024-25", pan=PAN_A)
    assert inc.total_income is None
    assert inc.gross_interest is None
    assert inc.taxable_interest is None
    assert inc.quality.state == "unknown"
    assert any(r.code == FOREIGN_INCOME_TAX_UNSUPPORTED for r in inc.quality.reasons)
    assert inc.events[0].tax_bucket == "manual_foreign_income"
    conn.close()


def test_inr_save_fingerprint_stable_and_reread_old_ignored_currency_csv_explains(
    tmp_path: Path,
) -> None:
    """Omitting currency or passing INR keeps the exact save fingerprint; re-reading an old USD-as-INR CSV gives a plain message."""
    from chavanni.core.ledger.save_keys import fingerprint_request_body
    from chavanni.web.schemas import ManualEventRequest

    base_req = ManualEventRequest(
        pan=PAN_A,
        kind="equity",
        name="HDFC Bank",
        isin="INE040A01034",
        event_type="BUY",
        trade_date="2024-01-15",
        quantity="10",
        price="1500",
        amount="15000",
        fees="0",
    )
    omit_all = {
        "fd_reference",
        "fd_rate_pct",
        "fd_maturity_date",
        "fd_instrument_id",
        "more_dates",
        "existing_instrument_id",
        "confirm_different_instrument",
        "indian_listed",
        "foreign_tax_withheld",
        "dividend_tax_date",
        "dividend_tax_country",
        "currency",
    }
    fp_default = fingerprint_request_body(base_req, omit=omit_all)
    fp_explicit_inr = fingerprint_request_body(
        base_req.model_copy(update={"currency": "INR"}), omit=omit_all
    )
    assert fp_default == fp_explicit_inr

    # Simulate an old import where a CSV had currency=USD but was previously saved in INR:
    # re-reading with the old INR instrument pin must fail with a plain undo-then-reimport message.
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-01-15", "83.00")
        old_inst_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'US0378331005', 'AAPL', NULL, 'Apple Inc', 'INR', '{}')"
            ).lastrowid
        )
    usd_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,BUY,2024-01-15,10,185,1850,0,USD\n"
    ).encode()
    parsed = parse_chavanni_csv(usd_csv)
    ikey = next(iter(parsed.instruments))
    with pytest.raises(IngestionError, match="previously saved in INR, but reading this file now gives USD"):
        preview_statement(
            conn,
            parsed,
            "sha-reread-old",
            "old_usd.csv",
            instrument_pins={ikey: old_inst_id},
            is_reread=True,
        )
    conn.close()


def test_undo_preserves_foreign_dividend_edits_and_clears(tmp_path: Path) -> None:
    """Editing or clearing foreign dividend tax fields survives undoing a later import."""
    from chavanni.core.ledger.mutations import edit_event

    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-06-10", "83.50")
        _add_fx(conn, "2024-09-10", "84.00")
        _add_fx(conn, "2024-11-10", "84.50")

    csv1 = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
        "currency,foreign_tax_withheld,dividend_tax_date,dividend_tax_country\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,BUY,2024-06-10,5,200,1000,0,USD,,,\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,DIVIDEND,2024-09-10,1,10,10,0,USD,2,2024-09-10,US\n"
    ).encode()
    _commit_csv(conn, cfg, csv1, "aapl1.csv")

    div_id = int(
        conn.execute(
            "SELECT id FROM ledger_events WHERE event_type = 'DIVIDEND' AND event_type != 'REVERSAL' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    )
    # Edit withheld amount, lower gross, change country, and clear tax date with "".
    edited = edit_event(
        conn,
        div_id,
        amount="1",
        foreign_tax_withheld="0.20",
        dividend_tax_date="",
        dividend_tax_country="IE",
    )
    assert edited["foreign_tax_withheld"] == "0.20"
    assert edited["dividend_tax_date"] is None
    assert edited["dividend_tax_country"] == "IE"

    csv2 = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,BUY,2024-11-10,2,220,440,0,USD\n"
    ).encode()
    res2 = _commit_csv(conn, cfg, csv2, "aapl2.csv")

    undo_res = reverse_import(conn, res2.import_file_id)
    assert undo_res.reversed_events >= 1

    # Active dividend still carries the edited values after undo replay.
    active_div = conn.execute(
        """
        SELECT amount, detail FROM ledger_events le
        WHERE le.event_type = 'DIVIDEND'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        """
    ).fetchone()
    assert active_div is not None
    import json

    det = json.loads(active_div["detail"] or "{}")
    assert Decimal(str(active_div["amount"])) == Decimal("1")
    assert det.get("foreign_tax_withheld") == "0.20"
    assert "dividend_tax_date" not in det
    assert det.get("dividend_tax_country") == "IE"
    conn.close()


def test_live_merger_target_blocks_other_currency_and_usd_merger_refuses_indian_isin(
    tmp_path: Path,
) -> None:
    """Merger/demerger targets with zero direct events still block ISIN release to another currency."""
    from chavanni.core.ledger.corporate_actions import CorporateActionError

    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-06-10", "83.50")
        _add_fx(conn, "2024-10-10", "84.00")

    # Hold 4 AAPL in INR, then record a 1:2 merger into NewCo (US5949181045).
    inr_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,BUY,2024-06-10,4,15000,60000,0,INR\n"
    ).encode()
    _commit_csv(conn, cfg, inr_csv, "aapl_inr.csv")
    aapl_id = int(
        conn.execute("SELECT id FROM instruments WHERE isin = 'US0378331005'").fetchone()[0]
    )
    with write_tx(conn):
        create_action(
            conn,
            parse_draft(
                instrument_id=aapl_id,
                action_kind="MERGER",
                ex_date="2024-08-01",
                ratio_num="1",
                ratio_den="2",
                new_isin="US5949181045",
                new_name="NewCo Corp",
            ),
        )

    # Attempting to import USD NewCo must be refused and must NOT strip US5949181045!
    usd_newco_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US5949181045,NEWCO,NewCo Corp,BUY,2024-10-10,1,400,400,0,USD\n"
    ).encode()
    with pytest.raises(IngestionError, match="already recorded in INR.*corporate actions"):
        _commit_csv(conn, cfg, usd_newco_csv, "newco_usd.csv")
    # Confirm NewCo's ISIN is still intact on the INR row.
    newco_row = conn.execute(
        "SELECT isin, currency FROM instruments WHERE isin = 'US5949181045'"
    ).fetchone()
    assert newco_row is not None and newco_row["currency"] == "INR"

    # Also verify a USD holding cannot merge into an Indian (IN*) ISIN.
    usd_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-2,{PAN_A},equity,US02079K3059,GOOGL,Alphabet Inc,BUY,2024-06-10,2,180,360,0,USD\n"
    ).encode()
    _commit_csv(conn, cfg, usd_csv, "googl_usd.csv")
    googl_id = int(
        conn.execute("SELECT id FROM instruments WHERE isin = 'US02079K3059'").fetchone()[0]
    )
    with pytest.raises(CorporateActionError, match="Indian ISIN"):
        with write_tx(conn):
            create_action(
                conn,
                parse_draft(
                    instrument_id=googl_id,
                    action_kind="MERGER",
                    ex_date="2024-09-01",
                    ratio_num="1",
                    ratio_den="1",
                    new_isin="INE040A01034",
                    new_name="HDFC Bank",
                ),
            )
    conn.close()


def test_dead_isin_release_allows_undoing_two_prior_tickerless_inr_imports(tmp_path: Path) -> None:
    """Two deleted INR imports with the same ISIN and no ticker can both be undone after USD switch."""
    from chavanni.core.ledger.mutations import delete_events

    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-06-10", "83.50")

    inr1 = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,,Apple Inc,BUY,2024-06-10,2,15000,30000,0,INR\n"
    ).encode()
    inr2 = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,,Apple Inc,BUY,2024-06-11,3,15100,45300,0,INR\n"
    ).encode()
    r1 = _commit_csv(conn, cfg, inr1, "inr1.csv")
    r2 = _commit_csv(conn, cfg, inr2, "inr2.csv")

    # Delete both INR rows by hand so the INR instrument has no live rows.
    ev_ids = [
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM ledger_events WHERE event_type != 'REVERSAL'"
        ).fetchall()
    ]
    delete_events(conn, ev_ids, reason="Wrong currency", confirm_shortfall=True)

    # Import USD Apple claiming US0378331005 (releases ISIN from dead INR instrument).
    usd_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,,Apple Inc,BUY,2024-06-10,2,185,370,0,USD\n"
    ).encode()
    _commit_csv(conn, cfg, usd_csv, "usd.csv")

    # Both dead INR imports can still be undone in either order without disturbing USD Apple.
    reverse_import(conn, r2.import_file_id)
    reverse_import(conn, r1.import_file_id)

    usd_inst = conn.execute(
        "SELECT id, currency FROM instruments WHERE isin = 'US0378331005'"
    ).fetchone()
    assert usd_inst is not None and usd_inst["currency"] == "USD"
    conn.close()


def test_preview_unknown_acq_date_duplicate_withholding_and_mapped_isolation(tmp_path: Path) -> None:
    """Preview omits fake FX on undated transfers, notes withheld diffs, and isolates mapped INR."""
    from chavanni.core.ingest.parsers.mapped import analyze_mapping

    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2024-06-10", "83.50")
        _add_fx(conn, "2024-09-10", "84.00")

    # 1. Undated USD TRANSFER_IN must NOT preview a converted rupee amount.
    tr_csv = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,TRANSFER_IN,2024-06-10,5,200,1000,0,USD\n"
    ).encode()
    tr_parsed = parse_chavanni_csv(tr_csv)
    tr_prev = preview_statement(conn, tr_parsed, "sha-tr-1", "tr.csv")
    assert len(tr_prev.diff_events) == 1
    assert tr_prev.diff_events[0].inr_amount is None
    assert tr_prev.diff_events[0].fx_rate is None

    # 2. Re-importing a dividend with different withheld tax warns that it won't be saved.
    div1 = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
        "currency,foreign_tax_withheld,dividend_tax_date,dividend_tax_country\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,DIVIDEND,2024-09-10,1,10,10,0,USD,2,2024-09-10,US\n"
    ).encode()
    _commit_csv(conn, cfg, div1, "div1.csv")

    div2_diff = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
        "currency,foreign_tax_withheld,dividend_tax_date,dividend_tax_country\n"
        f"ET-1,{PAN_A},equity,US0378331005,AAPL,Apple Inc,DIVIDEND,2024-09-10,1,10,10,0,USD,2.50,2024-09-10,US\n"
    ).encode()
    prev_diff = preview_statement(
        conn, parse_chavanni_csv(div2_diff), "sha-div-diff", "div2.csv"
    )
    assert prev_diff.diff_events[0].status == "duplicate"
    assert "won't be saved" in (prev_diff.diff_events[0].reason or "")

    # 3. Mapped INR CSV with ticker INFY does NOT auto-match an existing ISIN-less USD INFY ADR.
    with write_tx(conn):
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('equity', NULL, 'INFY', NULL, 'Infosys ADR', 'USD', '{}')"
        )
    mapped_csv = (
        b"Date,Symbol,Side,Qty,Price,Amount\n"
        b"2024-06-10,INFY,BUY,10,1500,15000\n"
    )
    m_prev = analyze_mapping(conn, mapped_csv, "broker.csv")
    # The ticker question for INFY must exist and must NOT auto-select or offer the USD ADR.
    iqs = (m_prev.get("questions") or {}).get("instruments") or []
    infy_qs = [q for q in iqs if str(q.get("label") or "").upper() == "INFY"]
    assert len(infy_qs) == 1
    assert infy_qs[0].get("value") is None
    assert infy_qs[0].get("candidates") == []
    conn.close()
