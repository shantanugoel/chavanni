"""Tests for E*TRADE Stock Plan imports (BenefitHistory, G&L_Expanded, Cash Transactions)."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient

from chavanni.cli.main import main as cli_main
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.income import compute_income
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.file_guidance import UnknownFileError
from chavanni.core.ingest.models import (
    CommitBlockedError,
    IngestionError,
    PreviewOutdatedError,
)
from chavanni.core.ingest.parsers import detect, parse
from chavanni.core.ingest.pipeline import (
    commit_import,
    commit_reread_import,
    preview_import,
    reread_import_preview,
    reverse_import,
)
from chavanni.core.ingest.pipeline.undo import commit_checksum, content_checksum
from chavanni.core.ledger.cache import LedgerCache
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.models import Ledger
from chavanni.core.ledger.mutations import delete_events, edit_event, insert_manual_event
from chavanni.core.ledger.reported_sales import UnlistedShares, missing_reported_sales
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.pans import pan_ids
from chavanni.core.rsu import new_manual_rsu_vest_key
from chavanni.core.tax.gains import GainsReport, realized_gains
from chavanni.core.tax.pack import TaxPackResult, build_tax_pack
from chavanni.core.tax.residency import set_tax_residency
from chavanni.mcp.server import restrict_ledger
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.support.app import fresh_db as _fresh_db

PAN_A = "ABCDE1234F"
PAN_B = "FGHIJ5678K"


def _wb_bytes(wb: openpyxl.Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def make_benefit_history_xlsx(
    *,
    rs_rows: list[dict[str, Any]] | None = None,
    espp_rows: list[dict[str, Any]] | None = None,
    options_rows: list[dict[str, Any]] | None = None,
    layout: str = "2026",
) -> bytes:
    """Build a synthetic E*TRADE BenefitHistory.xlsx matching 2025 (44 col) or 2026 (43 col) layout."""
    wb = openpyxl.Workbook()
    ws_rs = wb.active
    assert ws_rs is not None
    ws_rs.title = "Restricted Stock"

    if layout == "2025":
        rs_headers = [
            "Record Type", "Symbol", "Grant Date", "Grant Number", "Granted Qty.",
            "Tax Collection Shares", "Net Shares", "Withheld Qty.", "Vested Qty.",
            "Sellable Qty.", "Unvested Qty.", "Grant Type", "Date", "Event Type",
            "Qty. or Amount", "Vest Period", "Vest Date", "Granted Qty.", "Vested Qty.",
            "Released Qty", "Released Amount", "Sellable Qty.", "Total Taxes Paid",
            "Tax Description", "Taxable Gain", "Effective Tax Rate", "Withholding Amount", "",
        ]
    else:
        rs_headers = [
            "Record Type", "Symbol", "Grant Date", "Grant Number", "Granted Qty.",
            "Withheld Qty.", "Vested Qty.", "Sellable Qty.", "Blocked Qty.", "Unvested Qty.",
            "Grant Type", "Date", "Event Type", "Qty. or Amount",
            "Vest Period", "Vest Date", "Granted Qty.", "Vested Qty.",
            "Released Qty", "Released Amount", "Sellable Qty.", "Total Taxes Paid",
            "Tax Description", "Taxable Gain", "Effective Tax Rate", "Withholding Amount",
        ]
    ws_rs.append(rs_headers)

    for row in rs_rows or []:
        rec = row.get("record_type", "")
        if layout == "2025":
            # Replicate 2025 shift: Effective Tax Rate sits in Withholding Amount col, dollar
            # Withholding Amount sits in trailing blank-header col.
            out = [
                rec,
                row.get("symbol"),
                row.get("grant_date"),
                row.get("grant_number"),
                row.get("granted_qty"),
                row.get("tax_collection_shares"),
                row.get("net_shares"),
                row.get("withheld_qty"),
                row.get("grant_vested_qty"),
                row.get("grant_sellable_qty"),
                row.get("unvested_qty"),
                row.get("grant_type"),
                row.get("event_date"),
                row.get("event_type"),
                row.get("event_qty"),
                row.get("vest_period"),
                row.get("vest_date"),
                row.get("vs_granted_qty"),
                row.get("vs_vested_qty"),
                row.get("released_qty"),
                row.get("released_amount", 0 if rec == "Vest Schedule" else None),
                row.get("vs_sellable_qty"),
                row.get("total_taxes_paid"),
                row.get("tax_description"),
                row.get("taxable_gain"),
                None,
                row.get("effective_tax_rate"),
                row.get("withholding_amount"),
            ]
        else:
            out = [
                rec,
                row.get("symbol"),
                row.get("grant_date"),
                row.get("grant_number"),
                row.get("granted_qty"),
                row.get("withheld_qty"),
                row.get("grant_vested_qty"),
                row.get("grant_sellable_qty"),
                row.get("grant_blocked_qty"),
                row.get("unvested_qty"),
                row.get("grant_type"),
                row.get("event_date"),
                row.get("event_type"),
                row.get("event_qty"),
                row.get("vest_period"),
                row.get("vest_date"),
                row.get("vs_granted_qty"),
                row.get("vs_vested_qty"),
                row.get("released_qty"),
                row.get("released_amount", 0 if rec == "Vest Schedule" else None),
                row.get("vs_sellable_qty"),
                row.get("total_taxes_paid"),
                row.get("tax_description"),
                row.get("taxable_gain"),
                row.get("effective_tax_rate"),
                row.get("withholding_amount"),
            ]
        ws_rs.append(out)

    if espp_rows is not None:
        ws_espp = wb.create_sheet("ESPP")
        qual_hdr = "Qualified Plan?" if layout == "2026" else "Qualified Plan"
        ws_espp.append(
            [
                "Record Type", "Symbol", "Purchase Date", "Purchase Price", "Purchased Qty.",
                "Tax Collection Shares", "Net Shares", "Sellable Qty.", "Blocked Qty.", "Discount Percent",
                "Grant Date", qual_hdr, "Grant Date FMV", "Purchase Date FMV",
                "Date", "Event Type", "Qty",
            ]
        )
        for row in espp_rows:
            ws_espp.append(
                [
                    row.get("record_type"),
                    row.get("symbol"),
                    row.get("purchase_date"),
                    row.get("purchase_price"),
                    row.get("purchased_qty"),
                    row.get("tax_collection_shares"),
                    row.get("net_shares"),
                    row.get("sellable_qty"),
                    row.get("blocked_qty"),
                    row.get("discount_pct"),
                    row.get("grant_date"),
                    row.get("qualified_plan"),
                    row.get("grant_date_fmv"),
                    row.get("purchase_date_fmv"),
                    row.get("event_date"),
                    row.get("event_type"),
                    row.get("event_qty"),
                ]
            )

    if options_rows is not None:
        ws_opt = wb.create_sheet("Options")
        ws_opt.append(["Record Type", "Symbol", "Grant Number", "Date", "Event Type", "Qty. or Amount"])
        for row in options_rows:
            ws_opt.append(
                [
                    row.get("record_type"),
                    row.get("symbol"),
                    row.get("grant_number"),
                    row.get("event_date"),
                    row.get("event_type"),
                    row.get("event_qty"),
                ]
            )

    return _wb_bytes(wb)


def make_gl_expanded_xlsx(
    rows: list[dict[str, Any]],
    *,
    layout: str = "2026",
    date_format_fmv: bool = False,
) -> bytes:
    """Build a synthetic E*TRADE G&L_Expanded.xlsx, optionally styling Vest Date FMV as Excel dates."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "G&L_Expanded"
    qty_hdr = "Quantity" if layout == "2026" else "Qty."
    qual_hdr = "Qualified Plan?" if layout == "2026" else "Qualified Plan"
    headers = [
        "Record Type", "Symbol", "Plan Type", qty_hdr, "Date Acquired", "Date Sold",
        "Proceeds Per Share", "Total Proceeds", "Vest Date", "Vest Date FMV",
        "Ordinary Income Recognized Per Share", "Grant Number", "Order Number",
        "Order Type", "Disposition Type", qual_hdr,
    ]
    ws.append(headers)
    fmv_col = headers.index("Vest Date FMV") + 1
    for idx, row in enumerate(rows, start=2):
        ws.append(
            [
                row.get("record_type", "Sell"),
                row.get("symbol"),
                row.get("plan_type", "RS"),
                row.get("qty"),
                row.get("date_acquired"),
                row.get("date_sold"),
                row.get("proceeds_per_share"),
                row.get("total_proceeds"),
                row.get("vest_date"),
                row.get("vest_date_fmv"),
                row.get("ord_income_per_share"),
                row.get("grant_number"),
                row.get("order_number"),
                row.get("order_type", "Sell Restricted Stock"),
                row.get("disposition_type", ""),
                row.get("qualified_plan", ""),
            ]
        )
        if date_format_fmv and row.get("vest_date_fmv") is not None:
            ws.cell(row=idx, column=fmv_col).number_format = "m/d/yyyy"
    return _wb_bytes(wb)


def make_cash_transactions_xlsx(rows: list[tuple[str, str, Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Sheet1"
    ws.append(["Date", "Description", "Value $"])
    for r in rows:
        ws.append(list(r))
    return _wb_bytes(wb)


def make_by_benefit_type_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Restricted Stock"
    ws1.append(["Symbol", "Grant Date", "Sellable Qty.", "Sellable Est. Market Value", "Expected Gain/Loss"])
    ws1.append(["ACME", "01/15/2024", 100, "$12,000.00", "$2,000.00"])
    ws2 = wb.create_sheet("Other Holdings")
    ws2.append(["Symbol", "Qty", "Market Value"])
    return _wb_bytes(wb)


def make_minimal_pdf(page_text: str) -> bytes:
    """Create a minimal valid 1-page PDF containing `page_text` for pdfium inspection tests."""
    escaped = page_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
            + stream
            + b"endstream endobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def test_detection_and_wrong_file_guidance(tmp_path: Path) -> None:
    bh = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-1001", "granted_qty": 40},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1001", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "tax_description": "Federal", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
        ]
    )
    gl = make_gl_expanded_xlsx(
        [{"symbol": "ACME", "qty": 10, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 1200, "order_number": "ORD-1"}]
    )
    cash = make_cash_transactions_xlsx([("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 100.0)])
    by_bt = make_by_benefit_type_xlsx()

    assert detect(bh, "BenefitHistory.xlsx", None).parser == "etrade"
    assert detect(gl, "G&L_Expanded.xlsx", None).parser == "etrade"
    assert detect(cash, "Cash_Transactions_2025.xlsx", None).parser == "etrade"
    assert detect(by_bt, "ByBenefitType.xlsx", None).parser == "etrade"
    # Damaged zip must still fall back to zerodha cleanly
    assert detect(b"PK\x03\x04", "book.xlsx", None).parser == "zerodha"

    cfg, conn = _fresh_db(tmp_path)
    try:
        with pytest.raises(UnknownFileError) as ufe_bt:
            preview_import(conn, by_bt, "ByBenefitType.xlsx")
        detail_bt = ufe_bt.value.detail()
        assert detail_bt["brand"] == "E*TRADE"
        assert detail_bt["can_match_columns"] is False
        assert "BenefitHistory.xlsx" in detail_bt["guidance_note"]

        stmt_pdf = make_minimal_pdf("E*TRADE from Morgan Stanley Client Statement")
        with pytest.raises(UnknownFileError) as ufe_pdf:
            preview_import(conn, stmt_pdf, "ClientStatement_Q1.pdf")
        detail_pdf = ufe_pdf.value.detail()
        assert detail_pdf["brand"] == "E*TRADE"
        assert detail_pdf["can_match_columns"] is False
        assert "90-day statement PDF" in detail_pdf["guidance_note"]

        tc_pdf = make_minimal_pdf("E*TRADE from Morgan Stanley Trade Confirmation")
        with pytest.raises(UnknownFileError) as ufe_tc:
            preview_import(conn, tc_pdf, "TradeConfirmation.pdf")
        detail_tc = ufe_tc.value.detail()
        assert detail_tc["brand"] == "E*TRADE"
        assert detail_tc["can_match_columns"] is False
        assert "G&L_Expanded.xlsx" in detail_tc["guidance_note"]

        # Web API surfaces guidance_note and can_match_columns=False
        app = create_app(cfg)
        sess = create_session(conn)
        client = TestClient(app, base_url="http://localhost")
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        resp = client.post(
            "/api/imports/preview",
            headers={"Origin": "http://localhost"},
            files={"file": ("ByBenefitType.xlsx", by_bt, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert resp.status_code == 400
        body = resp.json()["detail"]
        assert body["code"] == "unknown_file"
        assert body["brand"] == "E*TRADE"
        assert body["can_match_columns"] is False
        assert "BenefitHistory.xlsx" in body["guidance_note"]
    finally:
        conn.close()


def test_benefit_history_net_withheld_gross_espp_options_and_2025_2026_dedup(tmp_path: Path) -> None:
    rs_rows = [
        # Employer 1 (ACME): net-share withholding (40 vested, 26 released, 14 withheld)
        {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-1001", "granted_qty": 80},
        {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1001", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
        {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1001", "event_date": "08/10/2025", "event_type": "Shares sold", "event_qty": 10},
        {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
        # Multi-jurisdiction tax lines repeating same Taxable Gain ($4,000) must NOT double FMV
        {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "tax_description": "Federal", "taxable_gain": 4000, "effective_tax_rate": "25%", "withholding_amount": 1000},
        {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "tax_description": "State", "taxable_gain": 4000, "effective_tax_rate": "10%", "withholding_amount": 400},
        # Employer 2 (BETA): gross release with taxes paid (no withheld count in BH)
        {"record_type": "Grant", "symbol": "BETA", "grant_number": "GR-1001", "granted_qty": 20},
        {"record_type": "Event", "symbol": "BETA", "grant_number": "GR-1001", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 20},
        {"record_type": "Vest Schedule", "symbol": "BETA", "grant_number": "GR-1001", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 20, "released_amount": 0, "total_taxes_paid": 600},
        {"record_type": "Tax Withholding", "symbol": "BETA", "grant_number": "GR-1001", "vest_period": "1", "tax_description": "India TDS", "taxable_gain": 3000, "effective_tax_rate": "20%", "withholding_amount": 600},
    ]
    espp_rows = [
        {
            "record_type": "Purchase",
            "symbol": "ACME",
            "purchase_date": "06/30/2025",
            "purchase_price": "$85.00",
            "purchased_qty": 12,
            "tax_collection_shares": 2,
            "net_shares": 10,
            "discount_pct": "15%",
            "grant_date": "01/01/2025",
            "grant_date_fmv": "$95.00",
            "purchase_date_fmv": "$100.00",
        },
        {
            "record_type": "Event",
            "symbol": "ACME",
            "event_date": "09/01/2025",
            "event_type": "SELL",
            "event_qty": 5,
        },
    ]
    options_rows = [
        {"record_type": "Grant", "symbol": "ACME", "grant_number": "OPT-1"},
        {"record_type": "Event", "symbol": "ACME", "grant_number": "OPT-1", "event_date": "07/01/2025", "event_type": "Shares exercised", "event_qty": 50},
    ]

    bh_2025 = make_benefit_history_xlsx(rs_rows=rs_rows, espp_rows=espp_rows, options_rows=options_rows, layout="2025")
    bh_2026 = make_benefit_history_xlsx(rs_rows=rs_rows, espp_rows=espp_rows, options_rows=options_rows, layout="2026")

    cfg, conn = _fresh_db(tmp_path)
    try:
        prev25 = preview_import(conn, bh_2025, "BenefitHistory_2025.xlsx")
        assert prev25.source_kind == "etrade_benefit_history"
        assert prev25.new_count == 3  # ACME RSU + BETA RSU + ACME ESPP
        assert any("Options sheet (1 grant(s), 1 exercise event(s))" in w for w in prev25.warnings)
        assert any("BETA: 1 RSU vest(s) show gross shares released with taxes paid" in w for w in prev25.warnings)
        assert len(prev25.source_facts.get("etrade_reported_sales", [])) == 2

        confs = {u.account_key: PAN_A for u in prev25.unconfirmed_accounts}
        prev25 = preview_import(conn, bh_2025, "BenefitHistory_2025.xlsx", pan_confirmations=confs)
        res25 = commit_import(conn, cfg, prev25, bh_2025, pan_confirmations=confs)
        assert res25.inserted_events == 3

        # Re-importing 2026 layout over 2025 layout deduplicates cleanly with zero conflicts
        prev26 = preview_import(conn, bh_2026, "BenefitHistory_2026.xlsx", pan_confirmations=confs)
        assert prev26.new_count == 0
        assert prev26.duplicate_count == 3
        assert prev26.conflict_count == 0

        # Check exact native ledger figures (ESPP cost at Purchase Date FMV $100, ACME net 26 @ $100)
        native = load_ledger(conn, basis="native")
        rep = replay_lots(native)
        holdings = {native.instruments[h.instrument_id].ticker: h for h in compute_holdings(native, rep)}
        assert holdings["ACME"].units == Decimal("36")  # 26 net RSU + 10 net ESPP
        assert holdings["ACME"].cost_basis == Decimal("3600.00")
        assert holdings["BETA"].units == Decimal("20")
        assert holdings["BETA"].cost_basis == Decimal("3000.00")
        # Both RSU events stored in one shared E*TRADE account
        assert len(native.accounts) == 1
        acc = next(iter(native.accounts.values()))
        assert acc.institution == "E*TRADE"
        assert acc.external_id == "STOCK-PLAN"
    finally:
        conn.close()


def test_gl_fmv_excel_serial_59_60_order_aggregation_and_cover_clash(tmp_path: Path) -> None:
    """Pins Opus B1 (date-formatted FMV serials 59/60), B3 (lot re-splits), and B4 (cover clash)."""
    fmv_values = [0.5, 59.99, 60, 60.5, 61, 415.3275]
    rows = [
        {
            "symbol": "ACME",
            "plan_type": "RS",
            "qty": 1,
            "date_acquired": "05/15/2025",
            "date_sold": "08/10/2025",
            "proceeds_per_share": 150,
            "total_proceeds": 150,
            "vest_date": "05/15/2025",
            "vest_date_fmv": val,
            "grant_number": f"GR-{i}",
            "order_number": f"ORD-{i}",
        }
        for i, val in enumerate(fmv_values, start=1)
    ]
    gl_bytes = make_gl_expanded_xlsx(rows, date_format_fmv=True)
    stmt = parse(detect(gl_bytes, "G&L_Expanded.xlsx", None), gl_bytes, "G&L_Expanded.xlsx")
    recovered = [Decimal(c["fmv"]) for c in stmt.source_facts["etrade_gl_fmv_checks"]]
    assert recovered == [Decimal(str(v)) for v in fmv_values]
    # Coverage dates intentionally unset on G&L so quiet years never trigger false coverage gaps
    assert stmt.accounts[0].coverage_start is None
    assert stmt.accounts[0].coverage_end is None

    # B3: re-split tax lots for the same Order Number deduplicate without double-counting,
    # and two identical blank-order fills both commit via occurrence numbering.
    cfg, conn = _fresh_db(tmp_path)
    try:
        bh = make_benefit_history_xlsx(
            rs_rows=[
                {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-W", "granted_qty": 40},
                {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-W", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
                {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-W", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
                {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-W", "vest_period": "1", "tax_description": "Federal", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
            ]
        )
        p_bh = preview_import(conn, bh, "BenefitHistory.xlsx")
        confs = {u.account_key: PAN_A for u in p_bh.unconfirmed_accounts}
        p_bh = preview_import(conn, bh, "BenefitHistory.xlsx", pan_confirmations=confs)
        commit_import(conn, cfg, p_bh, bh, pan_confirmations=confs)

        # G&L v1: order ORD-5001 as 10 shares, two identical blank-order fills of 2 shares,
        # plus an explicit cover sale clashing with the net-withheld vest (B4) and an option sale.
        gl_v1 = make_gl_expanded_xlsx(
            [
                {"symbol": "ACME", "plan_type": "RS", "qty": 10, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 1200, "order_number": "ORD-5001", "vest_date": "05/15/2025", "vest_date_fmv": 105, "grant_number": "GR-W"},
                {"symbol": "ACME", "plan_type": "RS", "qty": 2, "date_sold": "08/11/2025", "proceeds_per_share": 121, "total_proceeds": 242, "order_number": ""},
                {"symbol": "ACME", "plan_type": "RS", "qty": 2, "date_sold": "08/11/2025", "proceeds_per_share": 121, "total_proceeds": 242, "order_number": ""},
                {"symbol": "ACME", "plan_type": "RS", "qty": 14, "date_sold": "05/15/2025", "proceeds_per_share": 100, "total_proceeds": 1400, "order_number": "ORD-COV", "order_type": "Sell-to-Cover", "vest_date": "05/15/2025", "grant_number": "GR-W"},
                {"symbol": "ACME", "plan_type": "SO", "qty": 5, "date_sold": "08/12/2025", "proceeds_per_share": 122, "total_proceeds": 610, "order_number": "ORD-OPT"},
            ]
        )
        p_gl1 = preview_import(conn, gl_v1, "G&L_2025_v1.xlsx", pan_confirmations=confs)
        assert any("stock option (ESOP)" in w for w in p_gl1.warnings)
        # FMV cross-check notice ($105 vs $100)
        assert any("G&L reports Vest Date FMV $105.00" in w for w in p_gl1.warnings)
        # B4: cover sale marked problem, NOT aborting the 3 valid sales
        problems = [d for d in p_gl1.diff_events if d.status == "problem"]
        assert len(problems) == 1
        assert "withheld for tax" in problems[0].reason
        assert p_gl1.new_count == 3
        res_gl1 = commit_import(conn, cfg, p_gl1, gl_v1, pan_confirmations=confs)
        assert res_gl1.inserted_events == 3

        # G&L v2: same ORD-5001 re-split into 4 + 6 lot rows -> aggregates to 10 -> duplicate!
        gl_v2 = make_gl_expanded_xlsx(
            [
                {"symbol": "ACME", "plan_type": "RS", "qty": 4, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 480, "order_number": "ORD-5001"},
                {"symbol": "ACME", "plan_type": "RS", "qty": 6, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 720, "order_number": "ORD-5001"},
                # Different same-day order ORD-5002 must NOT conflict with ORD-5001 (trade_id)
                {"symbol": "ACME", "plan_type": "RS", "qty": 3, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 360, "order_number": "ORD-5002"},
            ],
            layout="2025",
        )
        p_gl2 = preview_import(conn, gl_v2, "G&L_2025_v2.xlsx", pan_confirmations=confs)
        assert p_gl2.duplicate_count == 1
        assert p_gl2.new_count == 1
        assert p_gl2.conflict_count == 0
    finally:
        conn.close()


def test_cash_transactions_matching_batch_order_memory_and_bidirectional(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pins Opus B2 & Astra #1: 0/1/many USD holdings, Cash-first batch, memory, undo, bidirectional."""
    cash_2025 = make_cash_transactions_xlsx(
        [
            ("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 100.00),
            ("06/01/2025", "ACME CORP NON RESIDENT WITHHOLDING", -25.00),
            ("07/01/2025", "ORPHAN INC NON RESIDENT WITHHOLDING", -5.00),
            ("07/15/2025", "ACME CORP DIVIDEND REINVESTMENT", -75.00),
            ("08/01/2025", "WIRE OUT TO BANK", -500.00),
        ]
    )
    cash_2026 = make_cash_transactions_xlsx(
        [
            ("06/01/2026", "ACME CORP REC 05/15/2026 PAY 06/01/2026", 120.00),
            ("06/01/2026", "ACME CORP NON RESIDENT WITHHOLDING", -30.00),
        ]
    )
    bh_two = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-1", "granted_qty": 10},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 10},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-1", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 1000, "effective_tax_rate": "0%", "withholding_amount": 0},
            {"record_type": "Grant", "symbol": "BETA", "grant_number": "GR-2", "granted_qty": 10},
            {"record_type": "Event", "symbol": "BETA", "grant_number": "GR-2", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 10},
            {"record_type": "Vest Schedule", "symbol": "BETA", "grant_number": "GR-2", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Tax Withholding", "symbol": "BETA", "grant_number": "GR-2", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 1000, "effective_tax_rate": "0%", "withholding_amount": 0},
        ]
    )

    cfg, conn = _fresh_db(tmp_path)
    try:
        # 1. Preview Cash BEFORE any USD holding exists
        p_cash0 = preview_import(conn, cash_2025, "Cash_Transactions_2025.xlsx")
        confs = {u.account_key: PAN_A for u in p_cash0.unconfirmed_accounts}
        p_cash0 = preview_import(conn, cash_2025, "Cash_Transactions_2025.xlsx", pan_confirmations=confs)
        assert p_cash0.new_count == 1
        assert any("orphan tax withholding" in w for w in p_cash0.warnings)
        assert any("dividend reinvestment" in w for w in p_cash0.warnings)
        assert any("non-trade cash movement" in n for n in p_cash0.info_notes)
        assert len(p_cash0.instrument_questions) == 1
        q0 = p_cash0.instrument_questions[0]
        assert q0.question_kind == "company_name_needs_holding"
        assert q0.blocking is False
        assert q0.candidates == ()

        # Committing Cash alone with 0 holdings and no answer is blocked
        with pytest.raises(CommitBlockedError, match="Import BenefitHistory.xlsx first"):
            commit_import(conn, cfg, p_cash0, cash_2025, pan_confirmations=confs)

        # 2. Simulate mixed batch: BenefitHistory commits while Cash preview is still open
        p_bh = preview_import(conn, bh_two, "BenefitHistory.xlsx", pan_confirmations=confs)
        commit_import(conn, cfg, p_bh, bh_two, pan_confirmations=confs)

        # Now committing the stale Cash preview raises PreviewOutdatedError so UI re-previews!
        with pytest.raises(PreviewOutdatedError):
            commit_import(conn, cfg, p_cash0, cash_2025, pan_confirmations=confs)

        # Re-previewing Cash now offers BOTH ACME and BETA (ACME ranked first!)
        p_cash1 = preview_import(conn, cash_2025, "Cash_Transactions_2025.xlsx", pan_confirmations=confs)
        assert len(p_cash1.instrument_questions) == 1
        q1 = p_cash1.instrument_questions[0]
        assert q1.question_kind == "company_name_matches_foreign_share"
        assert [c.ticker for c in q1.candidates] == ["ACME", "BETA"]
        acme_id = q1.candidates[0].instrument_id

        # Link to ACME and commit
        ans = {q1.instrument_key: f"use_existing:{acme_id}"}
        p_cash2 = preview_import(conn, cash_2025, "Cash_Transactions_2025.xlsx", pan_confirmations=confs, instrument_answers=ans)
        assert p_cash2.instrument_questions == []
        res_c25 = commit_import(conn, cfg, p_cash2, cash_2025, pan_confirmations=confs, instrument_answers=ans)
        assert res_c25.inserted_events == 1

        # Verify paired dividend + US withholding stored on ACME
        row = conn.execute(
            "SELECT instrument_id, amount, currency, detail FROM ledger_events WHERE event_type = 'DIVIDEND'"
        ).fetchone()
        assert int(row["instrument_id"]) == acme_id
        assert Decimal(row["amount"]) == Decimal("100.00")
        assert row["currency"] == "USD"
        assert '"foreign_tax_withheld": "25"' in row["detail"]
        assert '"dividend_tax_country": "US"' in row["detail"]

        # 3. Subsequent Cash import remembers ACME automatically (0 questions!)
        p_c26 = preview_import(conn, cash_2026, "Cash_Transactions_2026.xlsx", pan_confirmations=confs)
        assert p_c26.instrument_questions == []
        assert p_c26.instrument_pins.get("ETRADE_CO:ACME CORP") == acme_id

        # 4. Undoing the 2025 Cash import clears the remembered link!
        reverse_import(conn, res_c25.import_file_id)
        p_c26_after_undo = preview_import(conn, cash_2026, "Cash_Transactions_2026.xlsx", pan_confirmations=confs)
        assert len(p_c26_after_undo.instrument_questions) == 1

        # 5. CLI --ticker-match existing refuses when >1 candidate matches (real env-var CLI run)
        c26_path = tmp_path / "Cash_2026.xlsx"
        c26_path.write_bytes(cash_2026)
        monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
        monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
        capsys.readouterr()
        with pytest.raises(SystemExit) as cli_exc:
            cli_main(["import", str(c26_path), "--pan", PAN_A, "--ticker-match", "existing", "--commit"])
        assert cli_exc.value.code != 0
        cli_err = capsys.readouterr().err
        assert "more than one USD holding matches" in cli_err
    finally:
        conn.close()

    # 6. Bidirectional: Cash saved as separate share first, then BenefitHistory links onto it
    cfg2, conn2 = _fresh_db(tmp_path / "bidir")
    try:
        p0 = preview_import(conn2, cash_2025, "Cash_2025.xlsx")
        confs2 = {u.account_key: PAN_A for u in p0.unconfirmed_accounts}
        p0 = preview_import(
            conn2, cash_2025, "Cash_2025.xlsx",
            pan_confirmations=confs2,
            instrument_answers={"ETRADE_CO:ACME CORP": "different_share"},
        )
        assert p0.instrument_questions == []
        commit_import(
            conn2, cfg2, p0, cash_2025,
            pan_confirmations=confs2,
            instrument_answers={"ETRADE_CO:ACME CORP": "different_share"},
        )
        tl_row = conn2.execute("SELECT id, name, ticker FROM instruments WHERE currency = 'USD'").fetchone()
        assert tl_row["ticker"] is None

        bh_one = make_benefit_history_xlsx(
            rs_rows=[
                {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-1", "granted_qty": 10},
                {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 10},
                {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-1", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 0},
                {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 1000, "effective_tax_rate": "0%", "withholding_amount": 0},
            ]
        )
        pbh = preview_import(conn2, bh_one, "BenefitHistory.xlsx", pan_confirmations=confs2)
        assert len(pbh.instrument_questions) == 1
        assert pbh.instrument_questions[0].candidates[0].instrument_id == int(tl_row["id"])
        ans_link = {"EQUITY:ACME": f"use_existing:{tl_row['id']}"}
        pbh2 = preview_import(conn2, bh_one, "BenefitHistory.xlsx", pan_confirmations=confs2, instrument_answers=ans_link)
        res_bh_bidir = commit_import(conn2, cfg2, pbh2, bh_one, pan_confirmations=confs2, instrument_answers=ans_link)
        # Ticker backfilled onto the single merged USD instrument
        updated_row = conn2.execute("SELECT id, ticker FROM instruments WHERE id = ?", (tl_row["id"],)).fetchone()
        assert updated_row["ticker"] == "ACME"
        assert conn2.execute("SELECT COUNT(*) FROM instruments WHERE currency = 'USD'").fetchone()[0] == 1
        # Undoing BenefitHistory clears the backfilled ticker so re-importing asks again!
        reverse_import(conn2, res_bh_bidir.import_file_id)
        reverted_row = conn2.execute("SELECT id, ticker FROM instruments WHERE id = ?", (tl_row["id"],)).fetchone()
        assert reverted_row["ticker"] is None
        pbh_again = preview_import(conn2, bh_one, "BenefitHistory.xlsx", pan_confirmations=confs2)
        assert len(pbh_again.instrument_questions) == 1
    finally:
        conn2.close()


def test_manual_vest_conflicts_with_etrade_import_and_data_health_reminders(tmp_path: Path) -> None:
    """Pins Opus B5 (manual vest conflict), B6 & Astra #3 (Data Health reminders, re-read, archive)."""
    bh = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-10", "granted_qty": 20, "grant_sellable_qty": 15},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-10", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 20},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-10", "event_date": "08/10/2025", "event_type": "Shares sold", "event_qty": 5},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-10", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 20, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-10", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 2000, "effective_tax_rate": "0%", "withholding_amount": 0},
        ]
    )
    gl = make_gl_expanded_xlsx(
        [{"symbol": "ACME", "plan_type": "RS", "qty": 5, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 600, "order_number": "ORD-9"}]
    )

    cfg, conn = _fresh_db(tmp_path)
    try:
        # 1. Import G&L first -> Data Health shows etrade_missing_benefit_history
        p_gl = preview_import(conn, gl, "G&L_2025.xlsx")
        confs = {u.account_key: PAN_A for u in p_gl.unconfirmed_accounts}
        p_gl = preview_import(conn, gl, "G&L_2025.xlsx", pan_confirmations=confs)
        res_gl = commit_import(conn, cfg, p_gl, gl, pan_confirmations=confs)

        dh1 = build_data_health(load_ledger(conn), conn, cfg)
        assert any(it["code"] == "etrade_missing_benefit_history" for it in dh1["items"])

        # Undo G&L, then import BenefitHistory alone -> Data Health shows etrade_missing_gl
        reverse_import(conn, res_gl.import_file_id)
        p_bh = preview_import(conn, bh, "BenefitHistory.xlsx", pan_confirmations=confs)
        res_bh = commit_import(conn, cfg, p_bh, bh, pan_confirmations=confs)
        dh2 = build_data_health(load_ledger(conn), conn, cfg)
        missing_gl = [it for it in dh2["items"] if it["code"] == "etrade_missing_gl"]
        assert len(missing_gl) == 1
        assert "2025" in missing_gl[0]["detail"]
        # Scoped to PAN_A: PAN_B sees nothing
        dh2_b = build_data_health(load_ledger(conn), conn, cfg, pan=PAN_B)
        assert not any(it["code"] == "etrade_missing_gl" for it in dh2_b["items"])

        # Re-read BenefitHistory preserves source_facts
        rr_prev, _rr_bytes, _rr_ctx = reread_import_preview(conn, cfg, res_bh.import_file_id)
        assert rr_prev.source_facts.get("etrade_reported_sales")

        # Re-importing G&L clears etrade_missing_gl AND etrade_missing_benefit_history
        p_gl2 = preview_import(conn, gl, "G&L_2025.xlsx", pan_confirmations=confs)
        res_gl2 = commit_import(conn, cfg, p_gl2, gl, pan_confirmations=confs)
        dh3 = build_data_health(load_ledger(conn), conn, cfg)
        assert not any(it["code"].startswith("etrade_") for it in dh3["items"])

        # Ledger export archive succeeds cleanly with E*TRADE events
        archive_bytes = export_ledger_archive(conn)
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            assert "ledger_events.csv" in zf.namelist()

        # Undo G&L brings back etrade_missing_gl; undo BH removes it
        reverse_import(conn, res_gl2.import_file_id)
        dh4 = build_data_health(load_ledger(conn), conn, cfg)
        assert any(it["code"] == "etrade_missing_gl" for it in dh4["items"])
        reverse_import(conn, res_bh.import_file_id)
        dh5 = build_data_health(load_ledger(conn), conn, cfg)
        assert not any(it["code"] == "etrade_missing_gl" for it in dh5["items"])

        # B5: Manual RSU vest (rsu:<uuid>) on same day as BenefitHistory flags a conflict
        acc_id = int(conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()["id"])
        inst_id = int(conn.execute("SELECT id FROM instruments WHERE ticker = 'ACME' LIMIT 1").fetchone()["id"])
        insert_manual_event(
            conn,
            account_id=acc_id,
            instrument_id=inst_id,
            event_type="RSU_VEST",
            trade_date=date(2025, 5, 15),
            quantity=Decimal("20"),
            price=Decimal("100"),
            amount=Decimal("2000"),
            fees=Decimal("0"),
            now="2025-05-15T10:00:00+05:30",
            currency="USD",
            detail={"rsu_vest_key": new_manual_rsu_vest_key()},
        )
        conn.commit()
        p_conflict = preview_import(conn, bh, "BenefitHistory.xlsx", pan_confirmations=confs)
        assert p_conflict.conflict_count == 1
        assert p_conflict.new_count == 0
    finally:
        conn.close()


def test_oversized_cell_refused_in_etrade_child(tmp_path: Path) -> None:
    del tmp_path
    big_cash = make_cash_transactions_xlsx([("06/01/2025", "X" * 33_000, 10.0)])
    with pytest.raises(IngestionError, match=r"300|32,767"):
        parse(detect(big_cash, "Cash_Transactions_big.xlsx", None), big_cash, "Cash_Transactions_big.xlsx")


def _vest_history(released: str = "40", taxes: str = "1400") -> bytes:
    # The grant number is long on purpose: it is a name, not an amount.
    grant = {"symbol": "ACME", "grant_number": "12081600123456789012"}
    return make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", **grant, "granted_qty": 40},
            {"record_type": "Event", **grant, "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
            {"record_type": "Vest Schedule", **grant, "vest_period": "1", "vest_date": "05/15/2025", "released_qty": released, "released_amount": 0, "total_taxes_paid": taxes},
            {"record_type": "Tax Withholding", **grant, "vest_period": "1", "tax_description": "Fed", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
        ]
    )


def _espp_history(purchased: str = "12", discount: str = "15%", sold: str = "3") -> bytes:
    return make_benefit_history_xlsx(
        espp_rows=[
            {"record_type": "Purchase", "symbol": "ACME", "purchase_date": "06/30/2025", "purchase_price": "$85.00", "purchased_qty": purchased, "tax_collection_shares": 2, "net_shares": 10, "discount_pct": discount, "purchase_date_fmv": "$100.00"},
            {"record_type": "Event", "symbol": "ACME", "event_date": "08/10/2025", "event_type": "SELL", "event_qty": sold},
        ]
    )


def _gl_sale(qty: str = "1", price: str = "150") -> bytes:
    return make_gl_expanded_xlsx(
        [{"symbol": "ACME", "qty": qty, "date_acquired": "05/15/2025", "date_sold": "08/10/2025", "proceeds_per_share": price, "total_proceeds": "150", "order_number": "12081600123456789012"}]
    )


@pytest.mark.parametrize("raw", [_vest_history(), _espp_history(), _gl_sale()])
def test_ordinary_stock_plan_figures_with_long_reference_numbers_are_read(
    tmp_path: Path, raw: bytes
) -> None:
    _cfg, conn = _fresh_db(tmp_path)
    try:
        assert preview_import(conn, raw, "etrade.xlsx").new_count == 1
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (_vest_history(released="1e400"), "is too large"),
        (_vest_history(taxes="1e999999"), "is too large"),
        (_espp_history(purchased="1e999999"), "is too large"),
        (_espp_history(discount="1e999999%"), "is too large"),
        # Kept only to compare with G&L sales in Data Health, which adds them up.
        (_espp_history(sold="9e999999"), "is too large"),
        # Would become zero shares when a day's sales are added up.
        (_gl_sale(qty="1e-1000080"), "has too many decimal places"),
        (_espp_history(sold="(1e-1000080)"), "has too many decimal places"),
    ],
    ids=["released", "taxes", "purchased", "discount", "reported-sale", "tiny-sale", "bracketed"],
)
def test_stock_plan_figures_out_of_range_are_refused(
    tmp_path: Path, raw: bytes, problem: str
) -> None:
    _cfg, conn = _fresh_db(tmp_path)
    try:
        with pytest.raises(IngestionError, match=f"A number in this E\\*TRADE file {problem}"):
            preview_import(conn, raw, "etrade.xlsx")
    finally:
        conn.close()


def test_a_negative_sale_price_is_taken_from_the_total_proceeds(tmp_path: Path) -> None:
    cfg, conn = _fresh_db(tmp_path)
    raw = _gl_sale(price="($150.00)")
    try:
        preview = preview_import(conn, raw, "etrade.xlsx")
        assert [d.price for d in preview.diff_events] == [Decimal("150")]
        pans = {u.account_key: "ABCDE1234F" for u in preview.unconfirmed_accounts}
        commit_import(conn, cfg, preview, raw, pan_confirmations=pans)
        # The export reads its own file back and refuses a negative price.
        assert export_ledger_archive(conn)
    finally:
        conn.close()


def test_skipped_cover_sale_survives_undo_and_reread(tmp_path: Path) -> None:
    """A G&L cover sale skipped as `problem` must not break undo or re-read of any file."""
    bh = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-W", "granted_qty": 40},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-W", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-W", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-W", "vest_period": "1", "tax_description": "Federal", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
        ]
    )
    gl = make_gl_expanded_xlsx(
        [
            {"symbol": "ACME", "plan_type": "RS", "qty": 14, "date_sold": "05/15/2025", "proceeds_per_share": 100, "total_proceeds": 1400, "order_number": "ORD-COV", "order_type": "Sell-to-Cover", "vest_date": "05/15/2025", "grant_number": "GR-W"},
            {"symbol": "ACME", "plan_type": "RS", "qty": 6, "date_sold": "08/10/2025", "proceeds_per_share": 120, "total_proceeds": 720, "order_number": "ORD-SALE"},
        ]
    )
    cash = make_cash_transactions_xlsx([("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 50.00)])

    cfg, conn = _fresh_db(tmp_path)
    try:
        p_bh = preview_import(conn, bh, "BenefitHistory.xlsx")
        confs = {u.account_key: PAN_A for u in p_bh.unconfirmed_accounts}
        p_bh = preview_import(conn, bh, "BenefitHistory.xlsx", pan_confirmations=confs)
        res_bh = commit_import(conn, cfg, p_bh, bh, pan_confirmations=confs)

        p_gl = preview_import(conn, gl, "G&L_2025.xlsx", pan_confirmations=confs)
        assert sum(1 for d in p_gl.diff_events if d.status == "problem") == 1
        assert (p_gl.new_count, p_gl.duplicate_count) == (1, 0)
        # Only the 6-share sale changes holdings; the skipped 14 are not counted.
        assert [w for w in p_gl.warnings if w.startswith("Holdings")] == [
            "Holdings for ACME: removes 6 units."
        ]
        res_gl = commit_import(conn, cfg, p_gl, gl, pan_confirmations=confs)
        assert (res_gl.inserted_events, res_gl.skipped_duplicates) == (1, 0)
        assert any(w.startswith("Skipped cover sale on 2025-05-15 for ACME:") for w in res_gl.warnings)

        p_cash = preview_import(conn, cash, "Cash_2025.xlsx", pan_confirmations=confs)
        acme_id = p_cash.instrument_questions[0].candidates[0].instrument_id
        ans = {p_cash.instrument_questions[0].instrument_key: f"use_existing:{acme_id}"}
        p_cash = preview_import(conn, cash, "Cash_2025.xlsx", pan_confirmations=confs, instrument_answers=ans)
        res_cash = commit_import(conn, cfg, p_cash, cash, pan_confirmations=confs, instrument_answers=ans)

        # Re-reading G&L and BenefitHistory both succeed cleanly
        rr_gl, _, _ = reread_import_preview(conn, cfg, res_gl.import_file_id)
        assert sum(1 for d in rr_gl.diff_events if d.status == "problem") == 1
        rr_bh, _, _ = reread_import_preview(conn, cfg, res_bh.import_file_id)
        assert rr_bh.new_count == 1

        # Undoing Cash succeeds cleanly
        reverse_import(conn, res_cash.import_file_id)

        # Undoing BenefitHistory does NOT insert the skipped 14-share cover sale, and BH can be re-imported
        reverse_import(conn, res_bh.import_file_id)
        active_sells = conn.execute(
            """
            SELECT quantity FROM ledger_events le
            WHERE event_type = 'SELL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
              )
            """
        ).fetchall()
        assert [Decimal(r["quantity"]) for r in active_sells] == [Decimal("6")]

        p_bh_again = preview_import(conn, bh, "BenefitHistory.xlsx", pan_confirmations=confs)
        res_bh_again = commit_import(conn, cfg, p_bh_again, bh, pan_confirmations=confs)
        assert res_bh_again.inserted_events == 1
    finally:
        conn.close()


def test_cash_days_with_a_reversal_are_left_out_whole() -> None:
    """A day with a negative dividend or returned tax gives nothing, and says which day."""
    paid = "ACME CORP REC 05/15/2025 PAY 06/01/2025"
    tax = "ACME CORP NON RESIDENT WITHHOLDING"
    beta = "BETA INC REC 05/15/2025 PAY 06/01/2025"
    cash = make_cash_transactions_xlsx(
        [
            # Tax returned and taken again.
            ("06/01/2025", paid, 100),
            ("06/01/2025", tax, -25),
            ("06/01/2025", tax, 25),
            ("06/01/2025", tax, -15),
            # Another company on the same day is unaffected.
            ("06/01/2025", beta, 40),
            ("06/01/2025", "BETA INC NON RESIDENT WITHHOLDING", -10),
            # Dividend reversed and paid again.
            ("07/01/2025", paid, 100),
            ("07/01/2025", paid, -100),
            ("07/01/2025", paid, 100),
            # Only reversal rows.
            ("08/01/2025", paid, -100),
            ("08/05/2025", tax, 25),
            ("09/01/2025", paid, 50),
            ("09/01/2025", tax, -5),
            ("09/02/2025", "SOMETHING ELSE", 1),
            # No company name that can be matched.
            ("09/03/2025", "株式会社 NRA WITHHOLDING", 25),
        ]
    )
    stmt = parse(detect(cash, "Cash.xlsx", None), cash, "Cash.xlsx")
    assert [
        (e.instrument_key, e.trade_date, e.amount, e.detail.get("foreign_tax_withheld"))
        for e in stmt.events
    ] == [
        ("ETRADE_CO:BETA INC", date(2025, 6, 1), Decimal("40.00"), "10"),
        ("ETRADE_CO:ACME CORP", date(2025, 9, 1), Decimal("50.00"), "5"),
    ]
    assert stmt.warnings == [
        f"Skipped ACME CORP on {day}: the file takes back a dividend or returns tax for that "
        "day, so nothing from that day is added, and re-reading this file removes a dividend it "
        "added before. Enter the net dividend by hand, and check any already saved for that day."
        for day in ("2025-06-01", "2025-07-01", "2025-08-01", "2025-08-05")
    ] + ["Skipped 2 unrecognized row(s) in E*TRADE Cash Transactions."]


def test_vest_skipped_for_a_saved_cover_sale_adds_no_units(tmp_path: Path) -> None:
    gl = make_gl_expanded_xlsx(
        [
            {"symbol": "ACME", "plan_type": "RS", "qty": 4, "date_sold": "05/15/2025", "proceeds_per_share": 100, "total_proceeds": 400, "order_number": "ORD-COV", "order_type": "Sell-to-Cover", "vest_date": "05/15/2025", "grant_number": "GR-1"},
        ]
    )
    bh = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-1", "granted_qty": 10},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 6},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-1", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 400},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1", "vest_period": "1", "tax_description": "Federal", "taxable_gain": 1000, "effective_tax_rate": "40%", "withholding_amount": 400},
        ]
    )

    cfg, conn = _fresh_db(tmp_path)
    try:
        p_gl = preview_import(conn, gl, "G&L_2025.xlsx")
        confs = {u.account_key: PAN_A for u in p_gl.unconfirmed_accounts}
        p_gl = preview_import(conn, gl, "G&L_2025.xlsx", pan_confirmations=confs)
        commit_import(conn, cfg, p_gl, gl, pan_confirmations=confs)

        p_bh = preview_import(conn, bh, "BenefitHistory.xlsx", pan_confirmations=confs)
        assert [d.status for d in p_bh.diff_events] == ["problem"]
        assert (p_bh.new_count, p_bh.duplicate_count) == (0, 0)
        assert not any(w.startswith("Holdings") for w in p_bh.warnings)
        res = commit_import(conn, cfg, p_bh, bh, pan_confirmations=confs)
        assert (res.inserted_events, res.skipped_duplicates) == (0, 0)
        assert any(w.startswith("Skipped RSU vest on 2025-05-15 for ACME:") for w in res.warnings)
    finally:
        conn.close()


def test_release_matching_conflicting_tax_bases_and_unreadable_rows() -> None:
    """Covers split same-day releases, same-day/nearby vests, conflicting Taxable Gain, and bad rows."""
    bh = make_benefit_history_xlsx(
        rs_rows=[
            # Grant 1: split same-day release (60 + 40 = 100) with no tax -> 100 received, 0 withheld
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-SPLIT", "granted_qty": 100},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-SPLIT", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 60},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-SPLIT", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 40},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-SPLIT", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 100, "released_amount": 0, "total_taxes_paid": 0},
            # Conflicting tax bases (4000, 4000, 2500) must NOT sum to 10500!
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-SPLIT", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 4000, "effective_tax_rate": "0%", "withholding_amount": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-SPLIT", "vest_period": "1", "tax_description": "State", "taxable_gain": 4000, "effective_tax_rate": "0%", "withholding_amount": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-SPLIT", "vest_period": "1", "tax_description": "Local", "taxable_gain": 2500, "effective_tax_rate": "0%", "withholding_amount": 0},
            # Grant 2: nearby 12 May vest (no release) must NOT steal 15 May vest's exact release
            {"record_type": "Grant", "symbol": "BETA", "grant_number": "GR-NEAR", "granted_qty": 70},
            {"record_type": "Event", "symbol": "BETA", "grant_number": "GR-NEAR", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
            {"record_type": "Vest Schedule", "symbol": "BETA", "grant_number": "GR-NEAR", "vest_period": "1", "vest_date": "05/12/2025", "released_qty": 30, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Vest Schedule", "symbol": "BETA", "grant_number": "GR-NEAR", "vest_period": "2", "vest_date": "05/15/2025", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
            {"record_type": "Tax Withholding", "symbol": "BETA", "grant_number": "GR-NEAR", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 3000, "effective_tax_rate": "0%", "withholding_amount": 0},
            {"record_type": "Tax Withholding", "symbol": "BETA", "grant_number": "GR-NEAR", "vest_period": "2", "tax_description": "Fed", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
            # Grant 3: two vests on same day -> distinct rsu_vest_key values
            {"record_type": "Grant", "symbol": "GAMMA", "grant_number": "GR-DUPD", "granted_qty": 120},
            {"record_type": "Event", "symbol": "GAMMA", "grant_number": "GR-DUPD", "event_date": "06/01/2025", "event_type": "Shares released", "event_qty": 50},
            {"record_type": "Event", "symbol": "GAMMA", "grant_number": "GR-DUPD", "event_date": "06/01/2025", "event_type": "Shares released", "event_qty": 70},
            {"record_type": "Vest Schedule", "symbol": "GAMMA", "grant_number": "GR-DUPD", "vest_period": "1", "vest_date": "06/01/2025", "released_qty": 50, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Vest Schedule", "symbol": "GAMMA", "grant_number": "GR-DUPD", "vest_period": "2", "vest_date": "06/01/2025", "released_qty": 70, "released_amount": 0, "total_taxes_paid": 0},
            # Unreadable row (bad date / qty)
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-SPLIT", "event_date": "2025/08/10", "event_type": "Shares sold", "event_qty": "3 sh"},
        ]
    )
    stmt = parse(detect(bh, "BenefitHistory.xlsx", None), bh, "BenefitHistory.xlsx")
    by_sym = defaultdict(list)
    for ev in stmt.events:
        by_sym[ev.instrument_key].append(ev)

    # Grant 1: 100 shares, 0 withheld, cost unknown due to conflicting tax bases (no duplicate missing-FMV warning)
    acme_ev = by_sym["EQUITY:ACME"][0]
    assert acme_ev.quantity == Decimal("100")
    assert "withheld_shares" not in acme_ev.detail
    assert acme_ev.detail.get("cost_known") is False
    assert any("ACME:" in w and "conflicting Taxable Gain" in w for w in stmt.warnings)
    assert not any("ACME:" in w and "had no Taxable Gain" in w for w in stmt.warnings)
    assert any("unreadable row(s)" in w for w in stmt.warnings)

    # Grant 2: May 12 keeps full 30 gross; May 15 gets exact-date 26 net (14 withheld)
    beta_evs = sorted(by_sym["EQUITY:BETA"], key=lambda e: e.trade_date)
    assert [e.quantity for e in beta_evs] == [Decimal("30"), Decimal("26")]
    assert "withheld_shares" not in beta_evs[0].detail
    assert beta_evs[1].detail.get("withheld_shares") == "14"

    # Grant 3: two same-day vests share the stable grant:vest_date key so G&L links and incremental exports stay consistent
    gamma_keys = [e.detail["rsu_vest_key"] for e in by_sym["EQUITY:GAMMA"]]
    assert gamma_keys == ["etrade:rsu:GR-DUPD:2025-06-01", "etrade:rsu:GR-DUPD:2025-06-01"]


def test_generic_workbook_not_blocked_pdf_precedence_and_cash_pairing_and_owner_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers non-E*TRADE Est. Market Value sheet, PDF precedence, Cash pairing, multi-owner gate, CLI guard, and <dimension ref='A1'/>."""
    # 1. Generic workbook with "Est. Market Value" must NOT be flagged as E*TRADE ByBenefitType
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Portfolio"
    ws.append(["Date", "Symbol", "Qty", "Price", "Est. Market Value"])
    ws.append(["2025-05-01", "INFY", 10, 1500, 15000])
    generic_bytes = _wb_bytes(wb)
    assert detect(generic_bytes, "portfolio.xlsx", None).parser != "etrade"

    # 2. Client Statement PDF that mentions "trade confirmation" in disclosures still gets statement advice
    mixed_pdf = make_minimal_pdf("E*TRADE from Morgan Stanley Client Statement. See trade confirmation for details.")
    cfg, conn = _fresh_db(tmp_path)
    try:
        with pytest.raises(UnknownFileError) as ufe:
            preview_import(conn, mixed_pdf, "stmt.pdf")
        assert "90-day statement PDF" in ufe.value.detail()["guidance_note"]

        # 3. Cash same-day $100 and $10 dividends with out-of-order $2.50 and $25 withholdings
        cash_pair = make_cash_transactions_xlsx(
            [
                ("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 100.00),
                ("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 10.00),
                ("06/01/2025", "ACME CORP NON RESIDENT WITHHOLDING", -2.50),
                ("06/01/2025", "ACME CORP NON RESIDENT WITHHOLDING", -25.00),
            ]
        )
        stmt_c = parse(detect(cash_pair, "Cash.xlsx", None), cash_pair, "Cash.xlsx")
        paired = {ev.amount: ev.detail.get("foreign_tax_withheld") for ev in stmt_c.events}
        assert paired == {Decimal("100.00"): "25", Decimal("10.00"): "2.5"}

        # 4. G&L with one zero-proceeds row skips that row with warning instead of aborting file
        gl_zero = make_gl_expanded_xlsx(
            [
                {"symbol": "ACME", "qty": 5, "date_sold": "08/10/2025", "proceeds_per_share": 0, "total_proceeds": 0, "order_number": "ORD-Z"},
                {"symbol": "ACME", "qty": 5, "date_sold": "08/11/2025", "proceeds_per_share": 120, "total_proceeds": 600, "order_number": "ORD-OK"},
            ]
        )
        stmt_glz = parse(detect(gl_zero, "G&L.xlsx", None), gl_zero, "G&L.xlsx")
        assert len(stmt_glz.events) == 1
        assert any("non-positive Total Proceeds" in w for w in stmt_glz.warnings)

        # 5. Stale <dimension ref="A1"/> still reads all rows via reset_dimensions()
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(gl_zero), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename.startswith("xl/worksheets/sheet"):
                    text = raw.decode("utf-8")
                    import re as _re
                    text = _re.sub(r'<dimension ref="[^"]*"\s*/>', '<dimension ref="A1"/>', text)
                    raw = text.encode("utf-8")
                zout.writestr(item, raw)
        stmt_dim = parse(detect(buf.getvalue(), "G&L_dim.xlsx", None), buf.getvalue(), "G&L_dim.xlsx")
        assert len(stmt_dim.events) == 1

        # 6. Multi-owner gate: PAN A holds OTHR, PAN B commits Cash -> CommitBlockedError (NOT PreviewOutdatedError!)
        bh_othr = make_benefit_history_xlsx(
            rs_rows=[
                {"record_type": "Grant", "symbol": "OTHR", "grant_number": "GR-O", "granted_qty": 10},
                {"record_type": "Event", "symbol": "OTHR", "grant_number": "GR-O", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 10},
                {"record_type": "Vest Schedule", "symbol": "OTHR", "grant_number": "GR-O", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 0},
                {"record_type": "Tax Withholding", "symbol": "OTHR", "grant_number": "GR-O", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 1000, "effective_tax_rate": "0%", "withholding_amount": 0},
            ]
        )
        p_o = preview_import(conn, bh_othr, "BH_A.xlsx")
        confs_a = {u.account_key: PAN_A for u in p_o.unconfirmed_accounts}
        p_o = preview_import(conn, bh_othr, "BH_A.xlsx", pan_confirmations=confs_a)
        commit_import(conn, cfg, p_o, bh_othr, pan_confirmations=confs_a)

        cash_one = make_cash_transactions_xlsx([("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 40.00)])
        confs_b = {u.account_key: PAN_B for u in p_o.unconfirmed_accounts}
        p_cb = preview_import(conn, cash_one, "Cash_B.xlsx", pan_confirmations=confs_b)
        assert p_cb.instrument_questions[0].question_kind == "company_name_needs_holding"
        with pytest.raises(CommitBlockedError):
            commit_import(conn, cfg, p_cb, cash_one, pan_confirmations=confs_b)

        # 7. CLI refuses auto-linking ACME CORP to unrelated sole USD holding OTHR
        c_path = tmp_path / "Cash_A.xlsx"
        c_path.write_bytes(cash_one)
        monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
        monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
        capsys.readouterr()
        with pytest.raises(SystemExit) as exc_cli:
            cli_main(["import", str(c_path), "--pan", PAN_A, "--ticker-match", "existing", "--commit"])
        assert exc_cli.value.code != 0
        assert "unrelated holding" in capsys.readouterr().err

        # 8. Mixed batch with unrelated existing OTHR holding: Cash is non-blocking until ACME arrives
        p_ca = preview_import(conn, cash_one, "Cash_A.xlsx", pan_confirmations=confs_a)
        assert p_ca.instrument_questions[0].blocking is False
        bh_acme = make_benefit_history_xlsx(
            rs_rows=[
                {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-A", "granted_qty": 10},
                {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-A", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 10},
                {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-A", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 0},
                {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-A", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 1000, "effective_tax_rate": "0%", "withholding_amount": 0},
            ]
        )
        p_a = preview_import(conn, bh_acme, "BH_ACME.xlsx", pan_confirmations=confs_a)
        commit_import(conn, cfg, p_a, bh_acme, pan_confirmations=confs_a)
        with pytest.raises(PreviewOutdatedError):
            commit_import(conn, cfg, p_ca, cash_one, pan_confirmations=confs_a)
    finally:
        conn.close()


def test_same_day_vests_cover_link_company_matcher_empty_rows_and_stocks_bucket(
    tmp_path: Path,
) -> None:
    """Pins Opus v2 blockers 1 & 2, Fable blocker 1 (bounded peek), and should-fixes."""
    import time

    from chavanni.core.ingest.pipeline.common import company_tokens_match_candidate

    # 1. Company matcher: stop words, broad leading words, multi-word prefix, and single-letter tickers
    assert company_tokens_match_candidate("MICROSOFT CORPORATION", cand_ticker="ORCL", cand_name="ORACLE CORPORATION") is False
    assert company_tokens_match_candidate("AMERICAN EXPRESS", cand_ticker="AAL", cand_name="AMERICAN AIRLINES") is False
    assert company_tokens_match_candidate("BANK OF AMERICA", cand_ticker="BK", cand_name="BANK OF NEW YORK MELLON") is False
    assert company_tokens_match_candidate("APPLIED MATERIALS", cand_ticker="APLD", cand_name="APPLIED DIGITAL") is False
    assert company_tokens_match_candidate("MCDONALD'S CORP", cand_ticker="S", cand_name="SentinelOne") is False
    assert company_tokens_match_candidate("T ROWE PRICE GROUP", cand_ticker="T", cand_name="AT&T Inc") is False
    assert company_tokens_match_candidate("V", cand_ticker="V", cand_name="Visa Inc") is True
    assert company_tokens_match_candidate("F", cand_ticker="F", cand_name="Ford Motor Co") is True
    assert company_tokens_match_candidate("ACME HOLDINGS", cand_ticker="OTHR", cand_name="OTHER HOLDINGS") is False
    assert company_tokens_match_candidate("ACME CORP", cand_ticker="ACME", cand_name="ACME") is True

    # 2. Bounded sheet peek in detect_etrade: 100k empty rows must return None fast (<1s)
    empty_rows_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + "".join(f'<row r="{i}"><c r="A{i}"/></row>' for i in range(1, 100_001))
        + "</sheetData></worksheet>"
    ).encode("utf-8")
    base_xlsx = make_cash_transactions_xlsx([("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 10.0)])
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_xlsx), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
        for item in zin.infolist():
            raw = empty_rows_xml if item.filename == "xl/worksheets/sheet1.xml" else zin.read(item.filename)
            zout.writestr(item, raw)
    t0 = time.monotonic()
    assert detect(buf.getvalue(), "huge_empty.xlsx", None).parser != "etrade"
    assert time.monotonic() - t0 < 1.0

    # 3. Options + Other Holdings with generic Date/Symbol/Qty/Price headers is NOT ByBenefitType
    wb_gen = openpyxl.Workbook()
    ws_o = wb_gen.active
    assert ws_o is not None
    ws_o.title = "Options"
    ws_o.append(["Date", "Symbol", "Qty", "Price"])
    ws_o.append(["2025-05-01", "INFY", 10, 1500])
    ws_h = wb_gen.create_sheet("Other Holdings")
    ws_h.append(["Date", "Symbol", "Qty", "Price"])
    assert detect(_wb_bytes(wb_gen), "personal.xlsx", None).parser != "etrade"

    # 4. Same-day vests: incremental export adding vest 2 deduplicates vest 1, and G&L cover sale matches!
    bh_v1 = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-S", "granted_qty": 120},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-S", "event_date": "06/01/2025", "event_type": "Shares released", "event_qty": 50},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-S", "event_date": "08/10/2025", "event_type": "Shares sold", "event_qty": 10},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-S", "vest_period": "1", "vest_date": "06/01/2025", "released_qty": 50, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-S", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 5000, "effective_tax_rate": "0%", "withholding_amount": 0},
        ]
    )
    bh_v2 = make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-S", "granted_qty": 120},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-S", "event_date": "06/01/2025", "event_type": "Shares released", "event_qty": 50},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-S", "event_date": "06/01/2025", "event_type": "Shares released", "event_qty": 70},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-S", "event_date": "08/10/2025", "event_type": "Shares sold", "event_qty": 10},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-S", "vest_period": "1", "vest_date": "06/01/2025", "released_qty": 50, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-S", "vest_period": "2", "vest_date": "06/01/2025", "released_qty": 70, "released_amount": 0, "total_taxes_paid": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-S", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 5000, "effective_tax_rate": "0%", "withholding_amount": 0},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-S", "vest_period": "2", "tax_description": "Fed", "taxable_gain": 7000, "effective_tax_rate": "0%", "withholding_amount": 0},
        ]
    )
    gl_cov = make_gl_expanded_xlsx(
        [
            {"symbol": "ACME", "plan_type": "RS", "qty": 20, "date_sold": "06/01/2025", "proceeds_per_share": 100, "total_proceeds": 2000, "order_number": "ORD-C1", "order_type": "Sell-to-Cover", "vest_date": "06/01/2025", "vest_date_fmv": 110, "grant_number": "GR-S"},
        ]
    )
    cfg, conn = _fresh_db(tmp_path)
    try:
        p1 = preview_import(conn, bh_v1, "BH_v1.xlsx")
        confs = {u.account_key: PAN_A for u in p1.unconfirmed_accounts}
        p1 = preview_import(conn, bh_v1, "BH_v1.xlsx", pan_confirmations=confs)
        commit_import(conn, cfg, p1, bh_v1, pan_confirmations=confs)

        # Incremental v2 adds vest 2 while deduplicating vest 1 -> total 120, NOT 170!
        p2 = preview_import(conn, bh_v2, "BH_v2.xlsx", pan_confirmations=confs)
        assert p2.duplicate_count == 1
        assert p2.new_count == 1
        commit_import(conn, cfg, p2, bh_v2, pan_confirmations=confs)

        # Data Health shows etrade_missing_gl under bucket="stocks" too!
        dh_stocks = build_data_health(load_ledger(conn), conn, cfg, bucket="stocks")
        assert any(it["code"] == "etrade_missing_gl" for it in dh_stocks["items"])

        # G&L cover sale matches same-day vest (120 - 20 = 100) AND FMV cross-check notice fires!
        p_gl = preview_import(conn, gl_cov, "GL_cov.xlsx", pan_confirmations=confs)
        assert any("Vest Date FMV $110.00" in w for w in p_gl.warnings)
        commit_import(conn, cfg, p_gl, gl_cov, pan_confirmations=confs)
        native = load_ledger(conn, basis="native")
        rep = replay_lots(native)
        assert rep.unmatched_disposals == []
        holdings = compute_holdings(native, rep)
        assert holdings[0].units == Decimal("100")

        # Non-statement E*TRADE PDF (e.g. Form 1042-S) gets generic E*TRADE PDF guidance, not "90-day statement"
        tax_pdf = make_minimal_pdf("E*TRADE from Morgan Stanley Form 1042-S Foreign Person U.S. Source Income")
        with pytest.raises(UnknownFileError) as ufe_tax:
            preview_import(conn, tax_pdf, "1042S.pdf")
        assert "90-day statement" not in ufe_tax.value.detail()["guidance_note"]
        assert "BenefitHistory.xlsx" in ufe_tax.value.detail()["guidance_note"]
    finally:
        conn.close()


def test_multi_owner_usd_isin_link_memory_and_shared_employer(tmp_path: Path) -> None:
    """Two owners sharing an employer ticker must never cross-file sales onto the wrong instrument."""
    cfg, conn = _fresh_db(tmp_path)
    try:
        # 1. Owner A holds ACME with a US ISIN (10 shares)
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, created_at) "
            "VALUES (?, 'Owner A', '2025-01-10T10:00:00+05:30')",
            (PAN_A,),
        )
        cur_a = conn.execute(
            "INSERT INTO accounts (owner_pan, kind, institution, external_id, status, created_at) "
            "VALUES (?, 'broker', 'E*TRADE', 'STOCK-PLAN', 'active', '2025-01-10T10:00:00+05:30')",
            (PAN_A,),
        )
        acc_a = int(cur_a.lastrowid)
        cur_i = conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, name, currency, metadata) "
            "VALUES ('equity', 'US0000001234', 'ACME', 'Acme Corp', 'USD', '{\"indian_listed\": false}')"
        )
        isin_inst_id = int(cur_i.lastrowid)
        insert_manual_event(
            conn,
            account_id=acc_a,
            instrument_id=isin_inst_id,
            event_type="BUY",
            trade_date=date(2025, 1, 10),
            quantity=Decimal("10"),
            price=Decimal("100"),
            amount=Decimal("1000"),
            fees=Decimal("0"),
            now="2025-01-10T10:00:00+05:30",
            currency="USD",
        )
        conn.commit()

        gl_a1 = make_gl_expanded_xlsx(
            [{"symbol": "ACME", "plan_type": "RS", "qty": 2, "date_sold": "05/10/2025", "proceeds_per_share": 110, "total_proceeds": 220, "order_number": "ORD-A1"}]
        )
        gl_a2 = make_gl_expanded_xlsx(
            [{"symbol": "ACME", "plan_type": "RS", "qty": 2, "date_sold": "06/10/2025", "proceeds_per_share": 115, "total_proceeds": 230, "order_number": "ORD-A2"}]
        )
        bh_b = make_benefit_history_xlsx(
            rs_rows=[
                {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-B1", "granted_qty": 10},
                {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-B1", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 10},
                {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-B1", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 10, "released_amount": 0, "total_taxes_paid": 0},
                {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-B1", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 1000, "effective_tax_rate": "0%", "withholding_amount": 0},
            ]
        )

        # A imports first G&L -> prompted ("your existing holding") -> links to ISIN share
        p_a1 = preview_import(conn, gl_a1, "GL_A1.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A})
        assert len(p_a1.instrument_questions) == 1
        assert "your existing holding" in p_a1.instrument_questions[0].prompt
        ans_a = {"EQUITY:ACME": f"use_existing:{isin_inst_id}"}
        p_a1 = preview_import(conn, gl_a1, "GL_A1.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A}, instrument_answers=ans_a)
        res_a1 = commit_import(conn, cfg, p_a1, gl_a1, pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A}, instrument_answers=ans_a)

        # B imports BenefitHistory -> ALSO prompted ("a share already in this ledger") -> chooses different_share
        p_b = preview_import(conn, bh_b, "BH_B.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_B})
        assert len(p_b.instrument_questions) == 1
        assert "a share already in this ledger" in p_b.instrument_questions[0].prompt
        ans_b = {"EQUITY:ACME": "different_share"}
        p_b = preview_import(conn, bh_b, "BH_B.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_B}, instrument_answers=ans_b)
        commit_import(conn, cfg, p_b, bh_b, pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_B}, instrument_answers=ans_b)

        # A imports second G&L -> remembers A's ISIN pin (NOT hijacked by B's ISIN-less ACME!)
        p_a2 = preview_import(conn, gl_a2, "GL_A2.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A})
        assert p_a2.instrument_questions == []
        assert p_a2.instrument_pins.get("EQUITY:ACME") == isin_inst_id
        res_a2 = commit_import(conn, cfg, p_a2, gl_a2, pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A})

        native = load_ledger(conn, basis="native")
        rep = replay_lots(native)
        assert rep.unmatched_disposals == []
        a_holdings = compute_holdings(native, rep, pan=PAN_A)
        assert len(a_holdings) == 1
        assert a_holdings[0].units == Decimal("6")

        # Undoing A's first G&L leaves A's second G&L holding the remembered pin; undoing both
        # clears A's memory AND because B's ISIN-less ACME has no active events for A, A is asked
        # again on their next G&L (also covers the B-first import order!).
        reverse_import(conn, res_a1.import_file_id)
        p_a1_still_pinned = preview_import(conn, gl_a1, "GL_A1.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A})
        assert p_a1_still_pinned.instrument_questions == []
        assert p_a1_still_pinned.instrument_pins.get("EQUITY:ACME") == isin_inst_id

        reverse_import(conn, res_a2.import_file_id)
        p_a1_after_both_undone = preview_import(conn, gl_a1, "GL_A1.xlsx", pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A})
        assert len(p_a1_after_both_undone.instrument_questions) == 1
        assert p_a1_after_both_undone.instrument_questions[0].candidate_instrument_id == isin_inst_id
        p_a1_relinked = preview_import(
            conn,
            gl_a1,
            "GL_A1.xlsx",
            pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A},
            instrument_answers=ans_a,
        )
        commit_import(
            conn,
            cfg,
            p_a1_relinked,
            gl_a1,
            pan_confirmations={"broker:E*TRADE:STOCK-PLAN": PAN_A},
            instrument_answers=ans_a,
        )
        native2 = load_ledger(conn, basis="native")
        rep2 = replay_lots(native2)
        assert rep2.unmatched_disposals == []
        a_holdings2 = compute_holdings(native2, rep2, pan=PAN_A)
        assert len(a_holdings2) == 1
        assert a_holdings2[0].units == Decimal("8")
    finally:
        conn.close()


def _grant_rows(
    vests: list[tuple[str, float, int]],
    sales: list[tuple[str, int]],
    *,
    grant: str = "GR-1",
    held: float | str | None = "the rest",
    blocked: int | None = None,
    taxed: bool = False,
    released: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """One grant's rows. `released` gives the shares received when they aren't the gross vest."""
    if held == "the rest":
        gone = sum(qty for _day, qty in sales)
        held = sum((released or {}).get(day, qty) for day, qty, _value in vests) - gone
    base = {"symbol": "ACME", "grant_number": grant}
    rows: list[dict[str, Any]] = [
        {**base, "record_type": "Grant", "granted_qty": 1000, "grant_sellable_qty": held, "grant_blocked_qty": blocked}
    ]
    for day, qty, _value in vests:
        rows.append(
            {
                **base,
                "record_type": "Event",
                "event_date": day,
                "event_type": "Shares released",
                "event_qty": (released or {}).get(day, qty),
            }
        )
    for day, qty in sales:
        rows.append(
            {
                **base,
                "record_type": "Event",
                "event_date": day,
                "event_type": "Shares sold",
                "event_qty": qty,
            }
        )
    for n, (day, qty, value) in enumerate(vests, start=1):
        tax = qty * value * 0.35 if taxed else 0
        rows.append(
            {
                **base,
                "record_type": "Vest Schedule",
                "vest_period": str(n),
                "vest_date": day,
                "released_qty": qty,
                "released_amount": 0,
                "total_taxes_paid": tax,
            }
        )
        rows.append(
            {
                **base,
                "record_type": "Tax Withholding",
                "vest_period": str(n),
                "tax_description": "Fed",
                "taxable_gain": qty * value,
                "effective_tax_rate": "35%" if taxed else "0%",
                "withholding_amount": tax,
            }
        )
    return rows


class _StockPlan:
    """One person's E*TRADE files, read from synthetic workbooks, with the tax figures they give."""

    confirmations = {"broker:E*TRADE:STOCK-PLAN": PAN_A}

    def __init__(self, tmp_path: Path) -> None:
        self.cfg, self.conn = _fresh_db(tmp_path)
        # The bundled rates start in 2020.
        with write_tx(self.conn):
            self.conn.executemany(
                "INSERT INTO fx_rates (base, quote, as_of, source, rate) VALUES ('USD', 'INR', ?, 'manual', ?)",
                [("2018-04-30", "66.00"), ("2019-05-31", "69.00")],
            )

    def benefit_history(
        self, vests: list[tuple[str, float, int]], sales: list[tuple[str, int]], **grant: Any
    ) -> int:
        return self.import_grants(_grant_rows(vests, sales, **grant))

    def import_grants(
        self, *grants: list[dict[str, Any]], espp: list[dict[str, Any]] | None = None
    ) -> int:
        rows = [row for grant in grants for row in grant]
        return self._import(
            make_benefit_history_xlsx(rs_rows=rows, espp_rows=espp), "BenefitHistory.xlsx"
        )

    def gains_and_losses(self, *sales: tuple[str, int]) -> int:
        rows = [
            {"symbol": "ACME", "plan_type": "RS", "qty": qty, "date_sold": day, "proceeds_per_share": 120, "total_proceeds": qty * 120, "order_number": f"ORD-{day}"}
            for day, qty in sales
        ]
        return self._import(make_gl_expanded_xlsx(rows), f"G&L_{sales[0][0][-4:]}.xlsx")

    def _import(self, content: bytes, name: str) -> int:
        prev = preview_import(self.conn, content, name, pan_confirmations=self.confirmations)
        done = commit_import(self.conn, self.cfg, prev, content, pan_confirmations=self.confirmations)
        set_tax_residency(self.conn, PAN_A, "2025-26", True)
        return done.import_file_id

    def ledger(self) -> Ledger:
        return load_ledger(self.conn, as_of=date(2026, 12, 20))

    def gains(self, fy: str = "2025-26") -> GainsReport:
        return realized_gains(self.ledger(), fy, PAN_A)

    def pack(self, fy: str = "2025-26") -> TaxPackResult:
        ledger = self.ledger()
        return build_tax_pack(
            ledger=ledger,
            gains=realized_gains(ledger, fy, PAN_A),
            income=compute_income(ledger, fy, pan=PAN_A),
        )

    def reminder(self, pan: str | None = None) -> str | None:
        """The years Quality asks a Gains & Losses file for."""
        items = build_data_health(self.ledger(), self.conn, self.cfg, pan=pan)["items"]
        found = [it["detail"] for it in items if it["code"] == "etrade_missing_gl"]
        assert len(found) <= 1
        return found[0].removeprefix("Missing G&L_Expanded.xlsx for ") if found else None

    def account(self) -> int:
        return int(self.conn.execute("SELECT id FROM accounts WHERE institution = 'E*TRADE'").fetchone()[0])

    def share_id(self) -> int:
        return int(self.conn.execute("SELECT id FROM instruments WHERE ticker = 'ACME'").fetchone()[0])

    def other_account(self, name: str) -> int:
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                    " VALUES ('broker', ?, ?, ?, '2020-01-01')",
                    (name, name, PAN_A),
                ).lastrowid
            )

    def vest(self, day: str) -> sqlite3.Row:
        return self.conn.execute(
            "SELECT id, detail FROM ledger_events WHERE event_type = 'RSU_VEST' AND trade_date = ?",
            (day,),
        ).fetchone()

    def by_hand(
        self,
        event_type: str,
        day: date,
        qty: str,
        *,
        account: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        price = Decimal("120")
        insert_manual_event(
            self.conn,
            account_id=account or self.account(),
            instrument_id=self.share_id(),
            event_type=event_type,
            trade_date=day,
            quantity=Decimal(qty),
            price=price,
            amount=price * Decimal(qty),
            fees=Decimal("0"),
            now="2026-12-20T10:00:00+05:30",
            currency="USD",
            detail=detail,
        )
        self.conn.commit()


@pytest.fixture
def plan(tmp_path: Path) -> Iterator[_StockPlan]:
    p = _StockPlan(tmp_path)
    yield p
    p.conn.close()


# 100 shares vested in 2018 and were sold in 2019; 100 more vested in 2021 and were sold in 2025.
VESTS = [("05/15/2018", 100, 50), ("05/17/2021", 100, 80)]
SALE_2019, SALE_2025 = ("06/20/2019", 100), ("08/11/2025", 100)
SOLD_2025 = date(2025, 8, 11)


def test_sale_is_left_out_while_an_earlier_sale_is_known_to_be_missing(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [SALE_2019, SALE_2025])
    plan.gains_and_losses(SALE_2025)
    assert plan.reminder() == "2019"

    rep = plan.gains()
    assert rep.rows == []
    [left_out] = rep.incomplete_rows
    assert (left_out.status, left_out.reasons) == (
        "needs_earlier_sales",
        ("earlier_sales_missing",),
    )
    assert not rep.totals_complete
    # The purchase FIFO picked is the wrong one, so nothing taken from it is shown.
    assert (left_out.acq_date, left_out.actual_cost, left_out.edit_event_id) == (None, None, None)
    assert left_out.sale_consideration is not None and not left_out.needs_employer_value
    assert left_out.note is not None
    for words in ("ACME", "2019", "G&L_Expanded.xlsx", "by hand"):
        assert words in left_out.note
    assert "2025" not in left_out.note
    assert rep.other_method is not None
    assert (rep.other_method.short_gain, rep.other_method.long_gain) == (None, None)

    pack = plan.pack()
    assert not pack.complete
    [missing] = [m for m in pack.missing if m.kind == "sale"]
    assert missing.status == "needs_earlier_sales"
    assert "2019" in missing.what_to_enter and "G&L_Expanded.xlsx" in missing.what_to_enter

    client = TestClient(create_app(plan.cfg), base_url="http://localhost")
    client.cookies.set(session_cookie_name(plan.cfg), create_session(plan.conn).session_id)
    shown = client.get("/api/gains", params={"fy": "2025-26", "pan_id": pan_ids(plan.conn)[PAN_A]})
    [api_row] = shown.json()["incomplete_rows"]
    assert (api_row["status"], api_row["lot_event"], api_row["event_id"]) == (
        "needs_earlier_sales",
        None,
        None,
    )

    # With the 2019 file, the 2025 sale takes the 2021 shares.
    gl_2019 = plan.gains_and_losses(SALE_2019)
    assert plan.reminder() is None
    rep = plan.gains()
    assert rep.incomplete_rows == []
    [row] = rep.rows
    assert row.acq_date == date(2021, 5, 17)
    assert row.foreign is not None and row.foreign.native_cost == Decimal("8000")
    assert row.term == "LTCG"

    # Undoing it brings back both the reminder and the left-out sale.
    reverse_import(plan.conn, gl_2019)
    assert plan.reminder() == "2019"
    assert plan.gains().rows == []


def test_missing_sale_entered_by_hand_or_an_undone_benefit_history_clears_it(
    plan: _StockPlan,
) -> None:
    history = plan.benefit_history(VESTS, [SALE_2019, SALE_2025])
    plan.gains_and_losses(SALE_2025)
    plan.by_hand("SELL", date(2019, 6, 20), "60")
    assert plan.reminder() == "2019" and plan.gains().rows == []
    plan.by_hand("SELL", date(2019, 6, 20), "40")
    assert plan.reminder() is None
    [row] = plan.gains().rows
    assert row.acq_date == date(2021, 5, 17)

    reverse_import(plan.conn, history)
    assert plan.reminder() is None
    # Without the vests nothing says this is a company share.
    assert {r.status for r in plan.gains().incomplete_rows} == {"work_this_out_by_hand"}


def test_only_sales_from_the_missing_one_onwards_are_left_out(plan: _StockPlan) -> None:
    """In a partly covered year, a sale before the missing one stays worked out."""
    plan.benefit_history(
        VESTS, [("04/10/2025", 20), ("06/12/2025", 30), ("06/12/2025", 10), ("08/11/2025", 40)]
    )
    plan.gains_and_losses(("04/10/2025", 20), ("06/12/2025", 30), ("08/11/2025", 40))
    assert plan.reminder() == "2025"
    rep = plan.gains()
    assert [r.sell_date for r in rep.rows] == [date(2025, 4, 10)]
    assert [(r.sell_date, r.units, r.status) for r in rep.incomplete_rows] == [
        (date(2025, 6, 12), Decimal("10"), "sale_not_recorded"),
        (date(2025, 6, 12), Decimal("30"), "needs_earlier_sales"),
        (SOLD_2025, Decimal("40"), "needs_earlier_sales"),
    ]
    assert all("2025" in (r.note or "") for r in rep.incomplete_rows)


def test_a_missing_sale_follows_the_shares_to_another_account(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [SALE_2019])
    with write_tx(plan.conn):
        moved_to, apart = (
            int(
                plan.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                    " VALUES ('broker', ?, ?, ?, '2020-01-01')",
                    (name, name, PAN_A),
                ).lastrowid
            )
            for name in ("Second Broker", "Third Broker")
        )
    plan.by_hand("TRANSFER_OUT", date(2022, 3, 10), "100")
    plan.by_hand("TRANSFER_IN", date(2022, 3, 10), "100", account=moved_to)
    plan.by_hand("SELL", SOLD_2025, "10", account=moved_to)
    # Bought in the market and never mixed with the plan's shares.
    plan.by_hand("BUY", date(2023, 3, 10), "10", account=apart)
    plan.by_hand("SELL", SOLD_2025, "10", account=apart)

    rep = plan.gains()
    assert [r.account_id for r in rep.rows] == [apart]
    assert [(r.account_id, r.status) for r in rep.incomplete_rows] == [
        (moved_to, "needs_earlier_sales")
    ]


def test_shares_moved_before_the_missing_sale_are_not_in_doubt(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [("06/12/2024", 50)])
    with write_tx(plan.conn):
        other = int(
            plan.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('broker', 'Second Broker', 'B-2', ?, '2020-01-01')",
                (PAN_A,),
            ).lastrowid
        )
    plan.by_hand("TRANSFER_OUT", date(2022, 3, 10), "100")
    plan.by_hand("TRANSFER_IN", date(2022, 3, 10), "100", account=other)
    plan.by_hand("SELL", SOLD_2025, "10", account=other)
    assert plan.reminder() == "2024"
    rep = plan.gains()
    assert [r.acq_date for r in rep.rows] == [date(2018, 5, 15)] and rep.incomplete_rows == []


def test_a_split_after_the_missing_sale_keeps_later_sales_left_out(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [SALE_2019, ("08/11/2025", 200)])
    with write_tx(plan.conn):
        plan.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den,"
            " detail, source, created_at) VALUES (?, 'SPLIT', '2023-06-01', '2', '1', '{}', 'user', '2023-06-01')",
            (plan.share_id(),),
        )
    plan.gains_and_losses(("08/11/2025", 200))
    assert plan.gains().rows == []
    plan.gains_and_losses(SALE_2019)
    [row] = plan.gains().rows
    assert (row.acq_date, row.units) == (date(2021, 5, 17), Decimal("200"))


def test_missing_sales_reach_the_cached_and_limited_ledgers(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [SALE_2019, SALE_2025])
    plan.gains_and_losses(SALE_2025)
    cache = LedgerCache(plan.cfg.db_path)

    def left_out(ledger: Ledger) -> list[str]:
        return [r.status for r in realized_gains(ledger, "2025-26", PAN_A).incomplete_rows]

    day = date(2026, 12, 20)
    assert left_out(cache.get(day)) == ["needs_earlier_sales"]
    assert left_out(restrict_ledger(cache.get(day), {PAN_A})) == ["needs_earlier_sales"]
    other = restrict_ledger(cache.get(day), {PAN_B})
    assert missing_reported_sales(other) == () and other.benefit_histories == ()
    # An edited sale list is a new ledger, even when no other table changes.
    with write_tx(plan.conn):
        plan.conn.execute(
            "UPDATE import_commits SET content = replace(content, '\"2019-06-20\"', '\"2019-06-21\"'), content_sha = 'x'"
        )
    [missing] = missing_reported_sales(cache.get(day))
    assert missing.listed == ((date(2019, 6, 21), Decimal("100")),)
    plan.gains_and_losses(SALE_2019)
    assert left_out(cache.get(day)) == []


def test_a_cover_sale_still_uses_its_own_vest(plan: _StockPlan) -> None:
    """A cover sale draws only from its own vest, so a missing earlier sale can't change it."""
    plan.benefit_history(VESTS, [SALE_2019])
    detail = json.loads(
        plan.conn.execute(
            "SELECT detail FROM ledger_events WHERE event_type = 'RSU_VEST' AND trade_date = '2021-05-17'"
        ).fetchone()[0]
    )
    plan.by_hand("SELL", SOLD_2025, "10", detail={"linked_vest_key": detail["rsu_vest_key"]})
    [row] = plan.gains().rows
    assert row.acq_date == date(2021, 5, 17)


def test_etrade_sale_says_the_brokers_report_may_name_other_lots(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [("06/12/2025", 10), ("08/11/2025", 10)])
    plan.gains_and_losses(("06/12/2025", 10))
    plan.by_hand("SELL", SOLD_2025, "10")
    from_file, by_hand = plan.gains().rows
    said = [a for a in from_file.assumptions if "E*TRADE's own report may name different lots" in a]
    assert len(said) == 1
    assert not any("E*TRADE" in a for a in by_hand.assumptions)


def test_vest_with_no_rate_asks_for_the_employers_value_first(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [SALE_2025])
    plan.gains_and_losses(SALE_2025)
    with write_tx(plan.conn):
        plan.conn.execute("DELETE FROM fx_rates WHERE as_of = '2018-04-30'")
    rep = plan.gains()
    [left_out] = rep.incomplete_rows
    vest = int(
        plan.conn.execute(
            "SELECT id FROM ledger_events WHERE event_type = 'RSU_VEST' AND trade_date = '2018-05-15'"
        ).fetchone()[0]
    )
    assert left_out.needs_employer_value and left_out.edit_event_id == vest
    assert left_out.status == "needs_cost"
    [missing] = [
        m
        for m in plan.pack().missing
        if m.kind == "sale"
    ]
    for text in (left_out.note or "", missing.what_to_enter):
        assert text.index("salary tax") < text.index("exchange rate for 2018-04-30")

    edit_event(plan.conn, vest, employer_tax_inr_per_share="3300")
    [row] = plan.gains().rows
    assert row.cost_of_acquisition == Decimal("330000.00")


def test_a_sale_at_another_broker_does_not_stand_in_for_a_plan_sale(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [SALE_2019, SALE_2025])
    plan.gains_and_losses(SALE_2025)
    other = plan.other_account("Second Broker")
    plan.by_hand("BUY", date(2019, 5, 10), "100", account=other)
    plan.by_hand("SELL", date(2019, 6, 20), "100", account=other)
    assert plan.reminder() == "2019"
    assert plan.gains().rows == []
    assert "in the account that has the RSU or ESPP shares" in plan.pack().missing[0].what_to_enter


def test_overlapping_exports_are_added_up_by_date(plan: _StockPlan) -> None:
    """Neither file alone shows more sold than the 60 recorded."""
    june, july, august = ("06/20/2022", 40), ("07/20/2022", 20), ("08/22/2022", 40)
    plan.benefit_history(VESTS, [june, july])
    plan.benefit_history(VESTS, [july, august])
    plan.gains_and_losses(june, july)
    plan.gains_and_losses(SALE_2025)
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.listed == ((date(2022, 8, 22), Decimal("40")),)
    assert plan.gains().rows == []
    plan.gains_and_losses(august)
    assert plan.reminder() is None and len(plan.gains().rows) == 1


def test_same_day_sales_of_two_grants_or_plans_are_separate_sales(plan: _StockPlan) -> None:
    day = "06/20/2022"
    first = _grant_rows([VESTS[0]], [(day, 40)])
    second = _grant_rows([VESTS[1]], [(day, 40)], grant="GR-2")
    espp = [
        {
            "record_type": "Purchase",
            "symbol": "ACME",
            "purchase_date": "06/30/2021",
            "purchase_price": 85,
            "sellable_qty": 0, "purchased_qty": 40,
            "purchase_date_fmv": 100,
        },
        {
            "record_type": "Event",
            "symbol": "ACME",
            "event_date": day,
            "event_type": "SELL",
            "event_qty": 40,
        },
    ]
    plan.import_grants(first)
    plan.import_grants(second, espp=espp)
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.listed == ((date(2022, 6, 20), Decimal("120")),)


def test_reported_and_recorded_dates_may_differ_by_settlement(plan: _StockPlan) -> None:
    """Dates match first, so a nearby sale never hides one that is missing."""
    plan.benefit_history(VESTS, [("06/20/2022", 40), ("06/22/2022", 40), SALE_2025])
    plan.gains_and_losses(("06/22/2022", 40))
    plan.gains_and_losses(SALE_2025)
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.listed == ((date(2022, 6, 20), Decimal("40")),)
    plan.by_hand("SELL", date(2022, 6, 17), "40")
    assert plan.reminder() is None


def test_an_unrecorded_sale_is_missing_from_its_own_tax_year(plan: _StockPlan) -> None:
    """A sale in January belongs to the tax year that began the April before."""
    plan.benefit_history(VESTS, [("01/14/2026", 60)])
    rep = plan.gains("2025-26")
    [row] = rep.incomplete_rows
    assert (row.status, row.sell_date, row.units) == (
        "sale_not_recorded",
        date(2026, 1, 14),
        Decimal("60"),
    )
    assert row.transfer_expenses is None
    assert not rep.totals_complete and rep.excluded_sales_count == 1
    assert rep.other_method is not None and rep.other_method.short_gain is None
    pack = plan.pack()
    [missing] = pack.missing
    assert not pack.complete
    assert (missing.instrument_name, missing.sell_date, missing.units) == (
        "ACME",
        date(2026, 1, 14),
        Decimal("60"),
    )
    assert "G&L_Expanded.xlsx for 2026" in missing.what_to_enter
    assert plan.gains("2026-27").incomplete_rows == []

    plan.gains_and_losses(("01/14/2026", 60))
    assert len(plan.gains().rows) == 1 and plan.pack().complete


# 35 of each 100 vested were sold for tax, and the file lists only the later sale of the other 65.
TAXED = {"taxed": True, "held": 0}
KEPT_2019 = ("06/20/2019", 65)


def _sold_for_tax(plan: _StockPlan, **grant: Any) -> None:
    plan.benefit_history(VESTS, [KEPT_2019], **{**TAXED, "held": 65, **grant})
    plan.gains_and_losses(KEPT_2019)
    plan.gains_and_losses(("08/11/2025", 10))


def test_shares_sold_for_tax_without_a_listed_sale_keep_later_sales_out(plan: _StockPlan) -> None:
    _sold_for_tax(plan)
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.unlisted == (
        UnlistedShares("GR-1", Decimal("70"), (date(2018, 5, 15), date(2021, 5, 17))),
    )
    [left_out] = plan.gains().incomplete_rows
    assert left_out.status == "needs_earlier_sales"
    for words in (
        "70 of grant GR-1 (vests 2018-05-15, 2021-05-17)",
        "enter the shares withheld and lower the shares received to match",
        "link it to its vest",
    ):
        assert words in (left_out.note or "")
    assert not plan.pack().complete
    # Each vest's own year says so too; how many of the 70 are from it isn't known.
    [vest_year] = plan.gains("2021-22").incomplete_rows
    assert (vest_year.status, vest_year.units) == ("sale_not_recorded", None)
    assert "up to 70 of grant GR-1 (vests 2021-05-17)" in (vest_year.note or "")
    assert not plan.pack("2021-22").complete


def test_tax_sales_are_covered_by_a_file_a_linked_sale_or_withheld_shares(
    plan: _StockPlan,
) -> None:
    _sold_for_tax(plan)
    # From a Gains & Losses file: two days after the vest, not marked as a cover sale.
    plan.gains_and_losses(("05/17/2018", 35))
    [missing] = missing_reported_sales(plan.ledger())
    # Which vest the other 35 are from isn't known, so both stay in question.
    assert missing.unlisted == (
        UnlistedShares("GR-1", Decimal("35"), (date(2018, 5, 15), date(2021, 5, 17))),
    )
    vest = plan.vest("2021-05-17")
    key = json.loads(vest["detail"])["rsu_vest_key"]
    plan.by_hand("SELL", date(2021, 6, 30), "35", detail={"linked_vest_key": key})
    assert plan.reminder() is None
    [row] = plan.gains().rows
    assert row.acq_date == date(2021, 5, 17)

    cover = plan.conn.execute(
        "SELECT id FROM ledger_events WHERE event_type = 'SELL' AND trade_date = '2021-06-30'"
    ).fetchone()[0]
    delete_events(plan.conn, [cover])
    assert plan.reminder() == "2018, 2021" and plan.gains().rows == []
    edit_event(plan.conn, vest["id"], quantity="65", withheld_shares="35")
    assert plan.reminder() is None and len(plan.gains().rows) == 1


def test_a_later_sale_not_in_the_file_does_not_cover_shares_sold_for_tax(plan: _StockPlan) -> None:
    """A sale after the file was downloaded says nothing about the vest."""
    _sold_for_tax(plan)
    plan.gains_and_losses(("09/15/2025", 55))
    assert plan.reminder() == "2018, 2021"
    assert plan.gains().rows == []


@pytest.mark.parametrize(
    "grant",
    [
        # Withheld shares were never released.
        {"released": {"05/15/2018": 65, "05/17/2021": 65}},
        {"held": 100, "blocked": 35},
    ],
)
def test_net_vests_and_shares_still_held_are_not_a_gap(
    plan: _StockPlan, grant: dict[str, Any]
) -> None:
    _sold_for_tax(plan, **grant)
    assert plan.reminder() is None
    assert len(plan.gains().rows) == 1


def test_dividend_units_and_fractions_are_not_a_gap(plan: _StockPlan) -> None:
    # 102 were released with dividend units, and all were sold.
    plan.import_grants(
        _grant_rows([VESTS[0]], [("06/20/2019", 102)], released={"05/15/2018": 102}, **TAXED),
        _grant_rows([("05/17/2021", 100.6, 80)], [("08/11/2025", 100)], grant="GR-2", **TAXED),
    )
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.first_unlisted is None


def test_shares_moved_out_of_the_plan_are_not_sold_for_tax(plan: _StockPlan) -> None:
    """The file only shows that all 200 are gone: 130 were moved, so 70 were not."""
    plan.benefit_history(VESTS, [], **TAXED)
    other = plan.other_account("Second Broker")
    plan.by_hand("TRANSFER_OUT", date(2022, 3, 10), "130")
    plan.by_hand("TRANSFER_IN", date(2022, 3, 10), "130", account=other)
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.unlisted_units == Decimal("70")


def _as_read_before_balances(plan: _StockPlan) -> int:
    """Rewrite the Benefit History import as an earlier version saved it."""
    seq, file_id, instruments, saved = plan.conn.execute(
        "SELECT ic.seq, f.id, ic.instruments, ic.content FROM import_commits ic"
        " JOIN import_files f ON f.id = ic.import_file_id"
        " WHERE f.source_kind = 'etrade_benefit_history'"
    ).fetchone()
    earlier = json.loads(saved)
    del earlier["statement"]["source_facts"]["etrade_plan_balances"]
    sha = content_checksum(json.dumps(earlier))
    with write_tx(plan.conn):
        plan.conn.execute(
            "UPDATE import_commits SET content = ?, content_sha = ?, checksum = ? WHERE seq = ?",
            (json.dumps(earlier), sha, commit_checksum(seq, file_id, instruments, sha), seq),
        )
    return int(file_id)


def _reread(plan: _StockPlan, file_id: int) -> None:
    prev, content, context = reread_import_preview(plan.conn, plan.cfg, file_id)
    commit_reread_import(plan.conn, plan.cfg, prev, content, context)


@pytest.mark.parametrize("taxed", [True, False])
def test_a_file_read_before_this_check_is_asked_for_again(plan: _StockPlan, taxed: bool) -> None:
    """Also when the import has no salary tax: that doesn't show that nothing was sold for it."""
    _sold_for_tax(plan, taxed=taxed)
    file_id = _as_read_before_balances(plan)
    [left_out] = plan.gains().incomplete_rows
    assert "Read this file again" in (left_out.note or "")
    assert plan.reminder() == "Read BenefitHistory.xlsx again"
    # Entering sales isn't a substitute for reading the file.
    plan.gains_and_losses(("05/17/2018", 35), ("05/19/2021", 35))
    assert plan.reminder() == "Read BenefitHistory.xlsx again" and not plan.pack().complete

    _reread(plan, file_id)
    assert plan.reminder() is None and len(plan.gains().rows) == 1


def test_a_file_that_does_not_say_what_is_held_is_not_taken_as_no_gap(plan: _StockPlan) -> None:
    _sold_for_tax(plan, taxed=False, held=None)
    assert plan.reminder() == "Download BenefitHistory.xlsx again"
    assert plan.gains().rows == []
    plan.benefit_history(VESTS, [KEPT_2019], held=135)
    assert plan.reminder() is None and len(plan.gains().rows) == 1


def test_reading_a_file_again_does_not_make_it_newer(plan: _StockPlan) -> None:
    """The file is from 2023, so a transfer in 2024 can't explain the 70 it says are gone."""
    file_id = plan.benefit_history(VESTS, [], taxed=True, held=130)
    with write_tx(plan.conn):
        plan.conn.execute("UPDATE import_files SET imported_at = '2023-01-10T10:00:00+00:00'")
    other = plan.other_account("Second Broker")
    plan.by_hand("TRANSFER_OUT", date(2024, 3, 10), "130")
    plan.by_hand("TRANSFER_IN", date(2024, 3, 10), "130", account=other)
    plan.by_hand("SELL", SOLD_2025, "130", account=other)
    for _ in range(3):
        [missing] = missing_reported_sales(plan.ledger())
        assert missing.unlisted_units == Decimal("70")
        assert plan.gains().rows == []
        _reread(plan, file_id)


@pytest.mark.parametrize(("symbol", "grant"), [("OTHR", "GR-9"), ("ACME", "GR-9")])
def test_a_newer_file_of_other_shares_does_not_make_this_one_newer(
    plan: _StockPlan, symbol: str, grant: str
) -> None:
    plan.benefit_history(VESTS, [], taxed=True, held=130)
    with write_tx(plan.conn):
        plan.conn.execute("UPDATE import_files SET imported_at = '2023-01-10T10:00:00+00:00'")
    other = plan.other_account("Second Broker")
    plan.by_hand("TRANSFER_OUT", date(2024, 3, 10), "130")
    plan.by_hand("TRANSFER_IN", date(2024, 3, 10), "130", account=other)
    plan.by_hand("SELL", SOLD_2025, "130", account=other)
    rows = _grant_rows([("05/16/2022", 10, 90)], [], grant=grant)
    plan.import_grants([{**row, "symbol": symbol} for row in rows])
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.unlisted_units == Decimal("70")
    assert plan.gains().rows == []


def test_every_grant_and_vest_to_correct_is_named(plan: _StockPlan) -> None:
    first = [(f"05/15/{year}", 100, 50) for year in range(2016, 2022)]
    plan.import_grants(
        _grant_rows(first, [], taxed=True, held=390),
        _grant_rows([("06/15/2021", 40, 80)], [], grant="GR-2", taxed=True, held=26),
    )
    plan.gains_and_losses(("08/11/2025", 10))
    vests = ", ".join(f"{year}-05-15" for year in range(2016, 2022))
    [asked] = plan.pack().missing
    assert (
        f"210 of grant GR-1 (vests {vests}); 14 of grant GR-2 (vests 2021-06-15)"
        in asked.what_to_enter
    )
    [item] = [
        it
        for it in build_data_health(plan.ledger(), plan.conn, plan.cfg)["items"]
        if it["code"] == "etrade_missing_gl"
    ]
    assert asked.what_to_enter in item["explanation"]


def test_a_stray_sale_near_one_vest_does_not_rule_that_vest_out(plan: _StockPlan) -> None:
    _sold_for_tax(plan)
    plan.gains_and_losses(("05/16/2018", 1))
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.unlisted == (
        UnlistedShares("GR-1", Decimal("69"), (date(2018, 5, 15), date(2021, 5, 17))),
    )


def test_a_past_date_does_not_make_later_sales_a_gap(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [("08/12/2024", 50), ("08/11/2025", 150)])
    plan.gains_and_losses(("08/12/2024", 50))
    assert missing_reported_sales(load_ledger(plan.conn, as_of=date(2025, 3, 31))) == ()


def test_espp_shares_shown_as_sellable_and_blocked_are_counted_once(plan: _StockPlan) -> None:
    """60 of 100 are still held, so 40 left: 60 counted twice would hide them."""
    purchase = {"record_type": "Purchase", "symbol": "ACME", "purchase_date": "06/30/2021", "purchase_price": 85, "purchased_qty": 100, "purchase_date_fmv": 100, "sellable_qty": 60, "blocked_qty": 60}
    plan.import_grants(espp=[purchase])
    [missing] = missing_reported_sales(plan.ledger())
    assert missing.unlisted == (UnlistedShares(None, Decimal("40"), (date(2021, 6, 30),)),)
    assert plan.reminder() == "Check the ESPP shares that left the plan"
    plan.by_hand("SELL", date(2022, 6, 20), "40")
    assert plan.reminder() is None


def test_a_sale_that_found_too_few_shares_keeps_later_sales_out(plan: _StockPlan) -> None:
    """Its vest had 100 of the 120 it sold. The other 20 may be from the shares left of 2018."""
    plan.benefit_history(VESTS, [("06/30/2021", 120)])
    key = json.loads(plan.vest("2021-05-17")["detail"])["rsu_vest_key"]
    plan.by_hand("SELL", date(2021, 6, 30), "120", detail={"linked_vest_key": key})
    plan.by_hand("SELL", SOLD_2025, "10")
    assert missing_reported_sales(plan.ledger()) == ()
    rep = plan.gains()
    assert rep.rows == []
    [left_out] = rep.incomplete_rows
    assert left_out.reasons == ("unmatched_disposal",)
    assert "The ACME sale of 2021-06-30 is 20 shares short" in (left_out.note or "")
    assert not plan.pack().complete

    # Shares bought after the short sale can't be the ones it sold.
    plan.by_hand("BUY", date(2024, 9, 10), "50")
    plan.by_hand("SELL", date(2025, 9, 11), "95")
    assert [(r.acq_date, r.units) for r in plan.gains().rows] == [(date(2024, 9, 10), Decimal("5"))]


def test_withheld_shares_split_wrongly_across_vests_keep_later_sales_out(plan: _StockPlan) -> None:
    """The total is right, but 2 of the shares sold in 2019 are recorded on the 2021 vest."""

    def withheld(first: int, second: int) -> None:
        for day, shares in (("2018-05-15", first), ("2021-05-17", second)):
            vest = plan.conn.execute(
                "SELECT MAX(id) FROM ledger_events WHERE event_type = 'RSU_VEST' AND trade_date = ?",
                (day,),
            ).fetchone()[0]
            edit_event(plan.conn, vest, quantity=str(100 - shares), withheld_shares=str(shares))

    plan.benefit_history(VESTS, [KEPT_2019, ("08/11/2025", 10)], taxed=True, held=55)
    withheld(37, 33)
    plan.gains_and_losses(KEPT_2019)
    plan.gains_and_losses(("08/11/2025", 10))
    broker = plan.other_account("Second Broker")
    plan.by_hand("BUY", date(2022, 9, 12), "5", account=broker)
    plan.by_hand("SELL", SOLD_2025, "5", account=broker)
    assert missing_reported_sales(plan.ledger()) == ()

    rep = plan.gains()
    assert [r.acq_date for r in rep.rows] == [date(2022, 9, 12)]
    [left_out] = rep.incomplete_rows
    assert "The ACME sale of 2019-06-20 is 2 shares short" in (left_out.note or "")
    assert "withheld on each vest may be split wrongly" in (left_out.note or "")
    assert not plan.pack().complete

    withheld(35, 35)
    assert sorted(r.acq_date for r in plan.gains().rows) == [date(2021, 5, 17), date(2022, 9, 12)]
    assert plan.pack().complete


def test_a_short_plan_sale_keeps_out_plan_shares_already_moved_elsewhere(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [("06/30/2021", 120)], held=0)
    broker = plan.other_account("Second Broker")
    plan.by_hand("TRANSFER_OUT", date(2021, 6, 1), "100")
    plan.by_hand("TRANSFER_IN", date(2021, 6, 1), "100", account=broker)
    plan.by_hand("SELL", date(2021, 6, 30), "120")
    plan.by_hand("SELL", SOLD_2025, "50", account=broker)
    assert missing_reported_sales(plan.ledger()) == ()
    rep = plan.gains()
    assert rep.rows == []
    assert ["is 20 shares short" in (r.note or "") for r in rep.incomplete_rows] == [True]


@pytest.mark.parametrize(
    ("held", "asked"),
    [
        # Nothing was sold for tax: the 135 left are 270 after the split.
        (270, None),
        (200, "2018, 2021"),
    ],
)
def test_shares_held_after_a_split_are_compared_in_the_same_units(
    plan: _StockPlan, held: int, asked: str | None
) -> None:
    plan.benefit_history(VESTS, [KEPT_2019], taxed=True, held=held)
    plan.gains_and_losses(KEPT_2019)
    with write_tx(plan.conn):
        plan.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, ex_date, action_kind, ratio_num, "
            "ratio_den, source, created_at) "
            "VALUES (?, '2022-06-10', 'SPLIT', '2', '1', 'manual', '2022-06-10')",
            (plan.share_id(),),
        )
    assert plan.reminder() == asked
    # The 70 missing are 35 of the shares that vested.
    plan.gains_and_losses(("05/19/2021", 35))
    assert plan.reminder() is None


def test_lots_already_in_the_receiving_account_are_sold_first(plan: _StockPlan) -> None:
    """Nothing missing from the plan can change which shares were there before the transfer."""
    plan.benefit_history(VESTS, [SALE_2019])
    other = plan.other_account("Second Broker")
    plan.by_hand("BUY", date(2018, 5, 2), "15", account=other)
    plan.by_hand("TRANSFER_OUT", date(2022, 3, 10), "100")
    plan.by_hand("TRANSFER_IN", date(2022, 3, 10), "100", account=other)
    plan.by_hand("SELL", SOLD_2025, "20", account=other)
    rep = plan.gains()
    assert [(r.acq_date, r.units) for r in rep.rows] == [(date(2018, 5, 2), Decimal("15"))]
    assert [(r.status, r.units) for r in rep.incomplete_rows] == [
        ("needs_earlier_sales", Decimal("5"))
    ]


def test_a_sale_before_23_july_2024_asks_for_nothing_but_the_work(plan: _StockPlan) -> None:
    plan.benefit_history(VESTS, [("06/20/2024", 100)])
    plan.gains_and_losses(("06/20/2024", 100))
    with write_tx(plan.conn):
        plan.conn.execute("DELETE FROM fx_rates WHERE as_of = '2018-04-30'")
    [row] = plan.gains("2024-25").incomplete_rows
    assert (row.status, row.reasons) == (
        "work_this_out_by_hand",
        ("custom_asset_tax_unsupported",),
    )
    assert not row.needs_employer_value
    [missing] = plan.pack("2024-25").missing
    assert missing.what_to_enter == "Work this sale out by hand; the note says why."
    assert "needs" not in (missing.detail or "") and "employer" not in (missing.detail or "")
