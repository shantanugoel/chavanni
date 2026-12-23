"""Tests for Loans (liabilities), Overview net worth, Data Health, Chavanni CSV, MCP, and Bank EMI detection.

All PANs, lenders, account references, and bank statements below are synthetic.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
from fastapi.testclient import TestClient

from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.overview import compute_overview
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.loan_emi_detector import detect_loan_emis_from_bank_statement
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.loans import compute_loans, estimate_monthly_split, masked_loan_reference
from chavanni.core.ledger_export import export_ledger_archive, parse_ledger_export
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN_A = "ABCDE1234F"
PAN_B = "FGHIJ5678K"
ORIGIN = {"Origin": "https://localhost"}


def _setup(tmp_path: Path) -> tuple[Config, object]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _client(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _seed_equity_holding(cfg: Config, conn, *, pan: str = PAN_A) -> None:
    csv_bytes = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"BRK-1,{pan},equity,INE040A01034,HDFCBANK,Example Bank Ltd,BUY,2025-01-10,100,1000,100000,0\n"
    ).encode()
    prev = preview_import(conn, csv_bytes, "trades.csv")
    commit_import(
        conn,
        cfg,
        prev,
        csv_bytes,
        pan_confirmations={u.account_key: pan for u in prev.unconfirmed_accounts},
    )
    with write_tx(conn):
        inst = conn.execute("SELECT id FROM instruments WHERE isin = 'INE040A01034'").fetchone()
        conn.execute(
            "INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2026-06-15', 'nse_bhavcopy', '1200.00', 'INR')",
            (int(inst["id"]),),
        )


def test_loan_lifecycle_math_and_net_worth_isolation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: datetime(2026, 6, 15, 6, 0, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    try:
        _seed_equity_holding(cfg, conn)
        client = _client(cfg, conn)

        # Baseline Overview before any loan.
        ov_before = client.get("/api/overview").json()
        assert ov_before["net_worth"] == "120000.00"
        assert ov_before["total_assets"] == "120000.00"
        assert ov_before["total_liabilities"] == "0.00"
        assert ov_before["loans_count"] == 0
        assert ov_before["total_invested"] == "100000.00"
        assert ov_before["total_gain"] == "20000.00"

        # Create a loan via API with save_key idempotency.
        create_payload = {
            "save_key": "loan-save-key-001",
            "pan": PAN_A,
            "name": "Example Bank Home Loan",
            "lender": "Example Bank",
            "loan_type": "home",
            "reference": "LN-2025-0001",
            "rate_pct": "8.50",
            "rate_type": "floating",
            "emi_amount": "10000",
            "emi_day": 5,
            "end_date": "2035-04-05",
            "opening_principal": "50000",
            "opening_date": "2026-03-01",
        }
        r1 = client.post("/api/loans", json=create_payload, headers=ORIGIN)
        assert r1.status_code == 200, r1.text
        created = r1.json()
        assert created["reference_masked"] == masked_loan_reference("LN-2025-0001")
        inst_id = created["instrument_id"]
        acc_id = created["account_id"]

        # Same save_key + payload returns the same ids without duplicating.
        r_dup = client.post("/api/loans", json=create_payload, headers=ORIGIN)
        assert r_dup.status_code == 200
        assert r_dup.json()["event_id"] == created["event_id"]

        # Record two EMI payments across Indian FY boundary (Mar 2026 = FY 2025-26, Apr 2026 = FY 2026-27).
        p1 = client.post(
            f"/api/loans/{inst_id}/events",
            json={
                "account_id": acc_id,
                "event_type": "LOAN_PAYMENT",
                "trade_date": "2026-03-05",
                "amount": "10000",
                "principal_part": "6000",
                "interest_part": "4000",
            },
            headers=ORIGIN,
        )
        assert p1.status_code == 200, p1.text

        p2 = client.post(
            f"/api/loans/{inst_id}/events",
            json={
                "account_id": acc_id,
                "event_type": "LOAN_PAYMENT",
                "trade_date": "2026-05-20",
                "amount": "10000",
                "principal_part": "6500",
                "interest_part": "3500",
            },
            headers=ORIGIN,
        )
        assert p2.status_code == 200, p2.text

        # Record a prepayment of ₹7,500 -> remaining principal = 50,000 - 6,000 - 6,500 - 7,500 = 30,000.
        p3 = client.post(
            f"/api/loans/{inst_id}/events",
            json={
                "account_id": acc_id,
                "event_type": "LOAN_PREPAYMENT",
                "trade_date": "2026-06-01",
                "amount": "7500",
            },
            headers=ORIGIN,
        )
        assert p3.status_code == 200, p3.text

        # Verify summary math & FY interest split.
        summary = client.get("/api/loans/summary").json()
        assert summary["open_loans_count"] == 1
        assert summary["total_outstanding"] == "30000.00"
        assert summary["total_principal_paid"] == "20000.00"
        assert summary["total_interest_paid"] == "7500.00"
        assert summary["fy_interest_paid"] == {"2025-26": "4000.00", "2026-27": "3500.00"}

        # Overview reflects Net Worth = Assets (120,000) - Liabilities (30,000) = 90,000,
        # while Invested Capital, Unrealized P&L, TWR, XIRR, and Holdings remain UNCHANGED!
        ov_after = client.get("/api/overview").json()
        assert ov_after["total_assets"] == "120000.00"
        assert ov_after["total_liabilities"] == "30000.00"
        assert ov_after["net_worth"] == "90000.00"
        assert ov_after["loans_count"] == 1
        assert ov_after["monthly_emi_total"] == "10000.00"
        assert ov_after["total_invested"] == ov_before["total_invested"]
        assert ov_after["total_gain"] == ov_before["total_gain"]
        assert ov_after["xirr_pct"] == ov_before["xirr_pct"]
        assert ov_after["twr_pct"] == ov_before["twr_pct"]
        assert ov_after["holdings_count"] == 1

        # Verify equity holdings list is never polluted with loans.
        ledger = load_ledger(conn, as_of=today_ist())
        rep = replay_lots(ledger)
        assert len(compute_holdings(ledger, rep)) == 1
        assert len(compute_loans(ledger, rep)) == 1

        # Update terms (PATCH) and verify suggested split helper.
        upd = client.patch(
            f"/api/loans/{inst_id}",
            json={"account_id": acc_id, "rate_pct": "9.00"},
            headers=ORIGIN,
        )
        assert upd.status_code == 200
        est = estimate_monthly_split(Decimal("30000"), Decimal("9.00"), Decimal("10000"))
        assert est == (Decimal("9775.00"), Decimal("225.00"))

        # Record statement balance VALUATION = 0 closes the loan cleanly.
        close_res = client.post(
            f"/api/loans/{inst_id}/events",
            json={
                "account_id": acc_id,
                "event_type": "VALUATION",
                "trade_date": "2026-06-10",
                "amount": "0",
            },
            headers=ORIGIN,
        )
        assert close_res.status_code == 200
        summary_closed = client.get("/api/loans/summary").json()
        assert summary_closed["open_loans_count"] == 0
        assert summary_closed["total_outstanding"] == "0.00"
    finally:
        conn.close()


def test_loan_quality_flags_in_data_health(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: datetime(2026, 6, 15, 6, 0, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    try:
        client = _client(cfg, conn)
        # Loan 1: stale (no payment in >45 days).
        r1 = client.post(
            "/api/loans",
            json={
                "pan": PAN_A,
                "name": "Stale Car Loan",
                "loan_type": "car",
                "opening_principal": "400000",
                "opening_date": "2026-01-05",
            },
            headers=ORIGIN,
        )
        assert r1.status_code == 200

        # Loan 2: past end_date with open balance.
        r2 = client.post(
            "/api/loans",
            json={
                "pan": PAN_A,
                "name": "Past Due Personal Loan",
                "loan_type": "personal",
                "opening_principal": "100000",
                "opening_date": "2025-01-05",
                "end_date": "2026-05-01",
            },
            headers=ORIGIN,
        )
        assert r2.status_code == 200

        # Loan 3: unsplit EMI payment recorded without principal/interest split.
        r3 = client.post(
            "/api/loans",
            json={
                "pan": PAN_A,
                "name": "Unsplit Home Loan",
                "loan_type": "home",
                "opening_principal": "2000000",
                "opening_date": "2026-05-01",
            },
            headers=ORIGIN,
        )
        assert r3.status_code == 200
        j3 = r3.json()
        p_unsplit = client.post(
            f"/api/loans/{j3['instrument_id']}/events",
            json={
                "account_id": j3["account_id"],
                "event_type": "LOAN_PAYMENT",
                "trade_date": "2026-06-05",
                "amount": "22000",
            },
            headers=ORIGIN,
        )
        assert p_unsplit.status_code == 200

        ledger = load_ledger(conn, as_of=today_ist())
        health = build_data_health(ledger, conn, cfg, today=today_ist())
        codes = {item["code"] for item in health["items"]}
        assert "loan_stale_payment" in codes
        assert "loan_past_end_date" in codes
        assert "loan_unsplit_payments" in codes
    finally:
        conn.close()


def test_bank_statement_emi_detector_csv_xlsx_and_confirm(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: datetime(2026, 6, 15, 6, 0, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    try:
        # Realistic synthetic bank CSV with metadata preamble, two loans from same bank,
        # floating-rate tweak, weekend shift, plus non-loan SIP/insurance/utility/CC debits.
        bank_csv = (
            b"Example Bank Account Statement\n"
            b"Account Type,Savings\n"
            b"\n"
            b"Date,Narration,Chq/Ref No,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
            b"05/03/2026,ACH-DR-HDFC HOME LOAN EMI 99123,REF1,\"42,500.00\",,200000.00\n"
            b"06/04/2026,ACH-DR-HDFC HOME LOAN EMI 99124,REF2,\"42,500.00\",,157500.00\n"
            b"05/05/2026,ACH-DR-HDFC HOME LOAN EMI 99125,REF3,\"43,100.00\",,114400.00\n"
            b"10/03/2026,NACH-DR-KOTAK PRIME AUTO EMI 551,REF4,\"14,200.00\",,100200.00\n"
            b"11/04/2026,NACH-DR-KOTAK PRIME AUTO EMI 552,REF5,\"14,200.00\",,86000.00\n"
            b"10/05/2026,NACH-DR-KOTAK PRIME AUTO EMI 553,REF6,\"14,200.00\",,71800.00\n"
            b"07/03/2026,ACH-DR-BSE STAR MF SIP GROWW,REF7,\"15,000.00\",,56800.00\n"
            b"07/04/2026,ACH-DR-BSE STAR MF SIP GROWW,REF8,\"15,000.00\",,41800.00\n"
            b"07/05/2026,ACH-DR-BSE STAR MF SIP GROWW,REF9,\"15,000.00\",,26800.00\n"
            b"12/03/2026,UPI-NETFLIX SUBSCRIPTION,REF10,649.00,,26151.00\n"
            b"12/04/2026,UPI-NETFLIX SUBSCRIPTION,REF11,649.00,,25502.00\n"
            b"15/03/2026,NACH-DR-LIC OF INDIA POLICY PREMIUM,REF12,\"8,000.00\",,17502.00\n"
            b"18/03/2026,HDFC CREDIT CARD BILL PAYMENT,REF13,\"24,500.00\",,10000.00\n"
        )

        res = detect_loan_emis_from_bank_statement(bank_csv, "bank_stmt.csv", conn=conn)
        assert res.suppressed_non_loan_rows == 7  # 3 SIP + 2 Netflix + 1 LIC + 1 CC bill
        assert len(res.candidates) == 2

        by_type = {c.loan_type: c for c in res.candidates}
        assert "home" in by_type
        assert "car" in by_type
        assert by_type["home"].confidence == "high"
        assert by_type["home"].distinct_months == 3
        assert by_type["home"].typical_amount == Decimal("42500.00")
        assert by_type["car"].confidence == "high"
        assert by_type["car"].typical_amount == Decimal("14200.00")

        # Test XLSX upload via HTTP API + confirm + duplicate detection on re-scan!
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["Txn Date", "Transaction Remarks", "Debit Amount", "Credit Amount"])
        ws.append(["2026-03-05", "ACH-DR-HDFC HOME LOAN EMI 99123", 42500.0, None])
        ws.append(["2026-04-06", "ACH-DR-HDFC HOME LOAN EMI 99124", 42500.0, None])
        ws.append(["2026-05-05", "ACH-DR-HDFC HOME LOAN EMI 99125", 43100.0, None])
        xlsx_buf = io.BytesIO()
        wb.save(xlsx_buf)
        wb.close()

        client = _client(cfg, conn)
        detect_resp = client.post(
            "/api/loans/detect-bank-statement",
            files={
                "file": (
                    "statement.xlsx",
                    xlsx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=ORIGIN,
        )
        assert detect_resp.status_code == 200, detect_resp.text
        body = detect_resp.json()
        assert len(body["candidates"]) == 1
        cand = body["candidates"][0]
        assert cand["confidence"] == "high"
        assert len(cand["payments"]) == 3

        # Confirm the detected loan + its 3 EMI payments.
        confirm_resp = client.post(
            "/api/loans/confirm-detected",
            json={
                "pan": PAN_A,
                "items": [
                    {
                        "name": cand["suggested_name"],
                        "lender": cand["lender"],
                        "loan_type": cand["loan_type"],
                        "emi_amount": cand["typical_amount"],
                        "emi_day": cand["typical_day"],
                        "opening_principal": "3500000",
                        "opening_date": "2026-03-01",
                        "payments": [
                            {"trade_date": p["trade_date"], "amount": p["amount"], "narration": p["narration"]}
                            for p in cand["payments"]
                        ],
                    }
                ],
            },
            headers=ORIGIN,
        )
        assert confirm_resp.status_code == 200, confirm_resp.text
        conf_json = confirm_resp.json()
        assert conf_json["loans_created"] == 1
        assert conf_json["payments_added"] == 3
        assert conf_json["payments_skipped"] == 0

        # Re-scan the same statement: detector matches existing loan and flags all 3 payments recorded!
        rescan = client.post(
            "/api/loans/detect-bank-statement",
            files={"file": ("statement.csv", bank_csv, "text/csv")},
            headers=ORIGIN,
        ).json()
        home_cand = next(c for c in rescan["candidates"] if c["loan_type"] == "home")
        assert home_cand["matched_loan_id"] == conf_json["loan_ids"][0]
        assert all(p["already_recorded"] for p in home_cand["payments"])
    finally:
        conn.close()


def test_chavanni_csv_loan_import_undo_and_archive_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: datetime(2026, 6, 15, 6, 0, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    try:
        loan_csv = (
            "account,pan,kind,name,event_type,trade_date,amount,fees,loan_reference,loan_type,lender,loan_rate_pct,principal_part,interest_part\n"
            f"LOANS-1,{PAN_A},loan,Example Edu Loan,LOAN_DISBURSAL,2026-01-10,500000,0,EDU-001,education,Example Bank,9.25,,\n"
            f"LOANS-1,{PAN_A},loan,Example Edu Loan,LOAN_PAYMENT,2026-02-10,12000,0,EDU-001,education,Example Bank,9.25,8200,3800\n"
        ).encode()
        prev = preview_import(conn, loan_csv, "loans.csv")
        assert prev.new_count == 2
        res = commit_import(
            conn,
            cfg,
            prev,
            loan_csv,
            pan_confirmations={u.account_key: PAN_A for u in prev.unconfirmed_accounts},
        )
        assert res.inserted_events == 2

        # Re-importing the exact same CSV detects 2 duplicates.
        prev2 = preview_import(conn, loan_csv, "loans.csv")
        assert prev2.duplicate_count == 2
        assert prev2.new_count == 0

        ledger = load_ledger(conn, as_of=today_ist())
        rep = replay_lots(ledger)
        loans = compute_loans(ledger, rep)
        assert len(loans) == 1
        assert loans[0].outstanding_principal == Decimal("491800.00")
        assert loans[0].total_interest_paid == Decimal("3800.00")

        # Full ledger archive export parses back cleanly with loan events intact!
        archive_bytes = export_ledger_archive(conn)
        parsed_archive = parse_ledger_export(archive_bytes)
        assert len(parsed_archive.tables["ledger_events"]) == 2

        # Undo the CSV import cleanly removes the loan events.
        reverse_import(conn, res.import_file_id)
        ledger_after = load_ledger(conn, as_of=today_ist())
        assert compute_loans(ledger_after, replay_lots(ledger_after)) == []
    finally:
        conn.close()


def test_mcp_get_loans_and_pledge_hint(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import json

    from chavanni.mcp.server import create_mcp_server

    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: datetime(2026, 6, 15, 6, 0, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    try:
        client = _client(cfg, conn)
        r = client.post(
            "/api/loans",
            json={
                "pan": PAN_A,
                "name": "Example Car Loan",
                "lender": "Example Bank",
                "loan_type": "car",
                "reference": "CAR-2026-9876",
                "emi_amount": "15000",
                "opening_principal": "500000",
                "opening_date": "2026-06-01",
            },
            headers=ORIGIN,
        )
        assert r.status_code == 200

        # Seed a depository pledge-marked event so pledge_hints triggers for non-LAS portfolios.
        with write_tx(conn):
            acc_id = conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()["id"]
            inst_id = conn.execute(
                "INSERT INTO instruments (kind, name, isin, metadata) VALUES ('equity', 'Pledged Co Ltd', 'INE009A01021', '{}')"
            ).lastrowid
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, related_event_id,
                    source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at
                ) VALUES ('BUY', ?, ?, '2026-06-02', NULL, '10', '100', '1000', '0', 'INR', NULL,
                          'manual', NULL, 'pledge-test-1', 0, '{"narration": "MARGIN PLEDGE FOR LAMF"}', '2026-06-02T00:00:00+00:00')
                """,
                (int(acc_id), int(inst_id)),
            )

        mcp = create_mcp_server(cfg)
        raw = asyncio.run(mcp.call_tool("get_loans", {}))
        text = raw.content[0].text if hasattr(raw, "content") else raw[0][0].text
        payload = json.loads(text)
        assert payload["open_loans_count"] == 1
        assert payload["total_outstanding"] == "500000.00"
        assert payload["loans"][0]["reference_masked"] == "••••9876"
        assert len(payload["pledge_hints"]) == 1
        assert payload["pledge_hints"][0]["instrument_name"] == "Pledged Co Ltd"
    finally:
        conn.close()


def test_overview_with_only_loans_and_mcp_pan_isolation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: datetime(2026, 6, 15, 6, 0, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    try:
        client = _client(cfg, conn)
        r_a = client.post(
            "/api/loans",
            json={
                "pan": PAN_A,
                "name": "Member A Loan",
                "loan_type": "personal",
                "reference": "REF-AAAA-1111",
                "opening_principal": "250000",
                "opening_date": "2026-06-01",
            },
            headers=ORIGIN,
        )
        assert r_a.status_code == 200
        r_b = client.post(
            "/api/loans",
            json={
                "pan": PAN_B,
                "name": "Member B Loan",
                "loan_type": "car",
                "reference": "REF-BBBB-2222",
                "opening_principal": "600000",
                "opening_date": "2026-06-01",
            },
            headers=ORIGIN,
        )
        assert r_b.status_code == 200

        # Family Overview shows -8,50,000 net worth even with 0 asset holdings.
        ledger = load_ledger(conn, as_of=today_ist())
        ov = compute_overview(ledger, conn, cfg, pan=None, bucket="all", period="ALL", today=today_ist())
        assert ov.total_liabilities == "850000.00"
        assert ov.net_worth == "-850000.00"
        assert ov.loans_count == 2

        # PAN A scope only sees Member A's loan.
        ov_a = compute_overview(ledger, conn, cfg, pan=PAN_A, bucket="all", period="ALL", today=today_ist())
        assert ov_a.total_liabilities == "250000.00"
        assert ov_a.loans_count == 1
    finally:
        conn.close()
