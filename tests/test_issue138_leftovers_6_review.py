"""Fixes from the review of PR #172 (batch 6 of issue #138)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

import ca_world
import test_import_undo_origins as undo
import test_issue40_column_mapping as t40
import test_issue138_leftovers_5 as b5
import test_issue153_manual_account_person as t153
from chavanni.core import clock
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.mapped import analyze_mapping
from chavanni.core.ledger.corporate_actions import (
    CorporateActionError,
    create_action,
    delete_action,
    parse_draft,
    stored_actions,
)
from chavanni.core.ledger.engine import compute_holdings, load_ledger

PAN = t153.PAN
OTHER_PAN = t153.OTHER_PAN
THIRD_PAN = "ZZZZZ9999Z"
HDFC = t153.HDFC
FUND = t153.FUND_ISIN
HDFC_FUND = t153.HDFC_FUND_ISIN
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _fund_manual(client, *, pan=PAN, account="12345678", isin=FUND, qty="4", **kw):
    payload = {
        "pan": pan,
        "kind": "mutual_fund",
        "isin": isin,
        "ticker": "",
        "name": "Made Up Fund",
        "account_external_id": account,
        "quantity": qty,
        "price": "50",
        "amount": str(D(qty) * D("50")),
        "fees": "0",
        "trade_date": "2025-04-10",
    }
    payload.update(kw)
    return t153.manual(client, **payload)


# --- B4: account names compare through one key -------------------------------------------


def test_joiner_only_names_are_one_account_in_files(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    header = t153.csv_header()
    first = [
        ("पिता\u200cजी", PAN, "ppf", "", "", "Public Provident Fund", "CONTRIBUTION",
         "2025-04-05", "1", "1", "1000", "0"),
        ("पिता\u200cजी", PAN, "ppf", "", "", "Public Provident Fund", "CONTRIBUTION",
         "2025-04-06", "1", "1", "1000", "0"),
    ]
    second = [
        ("पिताजी", PAN, "ppf", "", "", "Public Provident Fund", "CONTRIBUTION",
         "2025-04-05", "1", "1", "1000", "0"),
        ("पिताजी", PAN, "ppf", "", "", "Public Provident Fund", "CONTRIBUTION",
         "2025-04-06", "1", "1", "1000", "0"),
        ("पिताजी", PAN, "ppf", "", "", "Public Provident Fund", "CONTRIBUTION",
         "2025-04-07", "1", "1", "1000", "0"),
    ]
    t153.import_file(conn, cfg, t153.chavanni(*first, header=header), "a.csv", pan=PAN)
    raw = t153.chavanni(*second, header=header)
    prev = t153.preview_import(conn, raw, "b.csv", pan_confirmations={})
    assert prev.duplicate_count == 2 and prev.new_count == 1
    t153.import_file(conn, cfg, raw, "b.csv", pan=PAN)
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1
    invested = conn.execute("SELECT SUM(CAST(amount AS REAL)) FROM ledger_events WHERE event_type != 'REVERSAL'").fetchone()[0]
    assert invested == 3000
    conn.close()


# --- B5: a person's own folio comes first ------------------------------------------------


def test_own_folio_comes_before_another_persons_hand_folio(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        r = _fund_manual(client, pan=PAN, account="12345678", qty="4")
        assert r.status_code == 200, r.text
        a_account = r.json()["account_id"]
    # B's own CAS is for folio 12345678 too.
    t153.import_file(
        conn, cfg, b"%PDF-1.4 b-cas", "b.pdf", pan=OTHER_PAN,
        cas_model=t153._summary_cas("2026-04-30", "12345678", 4, pan=OTHER_PAN),
    )
    own = [a for a in t153.active_accounts(conn) if a[4] == OTHER_PAN and a[1] == "mf_folio"]
    assert own, t153.active_accounts(conn)
    with t153.client_for(cfg, conn) as client:
        r = _fund_manual(client, pan=OTHER_PAN, account="12345678", qty="4", trade_date="2025-05-10")
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] == own[0][0]
        assert r.json()["account_id"] != a_account
    conn.close()


# --- B6: linked joint statement must list the account owner -----------------------------


def test_joint_statement_of_two_other_people_cannot_link_to_someone_elses_account(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from casparser.types import DematOwner

    cfg, conn = t153.setup(tmp_path)
    raw_buy = t153.chavanni(
        t153.equity_row("1208160012345678", PAN, "10", "2025-01-10", institution="CDSL"),
        header=t153.csv_header(institution=True),
    )
    t153.import_file(conn, cfg, raw_buy, "first.csv", pan=PAN)
    account_id = next(a[0] for a in t153.active_accounts(conn) if a[1] == "demat")
    # Build a joint CDSL CAS with owners B and C, without A.
    from casparser.enums import FileType
    from casparser.types import DematAccount, Equity, InvestorInfo, NSDLCASData, StatementPeriod

    bo_id = "1208160012345678"
    model = NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": "2026-04-30"}),
        investor_info=InvestorInfo(name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Joint Demat", type="CDSL Demat Account", dp_id=bo_id[:8], client_id=bo_id[8:],
                folios=1, balance=D("1200"),
                owners=[
                    DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
                    DematOwner(name="Ravi Sharma", PAN=THIRD_PAN),
                ],
                equities=[Equity(name="HDFC Bank Ltd", isin=HDFC, num_shares=D("12"), price=D("100"), value=D("1200"), symbol="HDFCBANK", exchange="NSE")],
                mutual_funds=[], bonds=[],
            )
        ],
    )
    raw = b"%PDF-1.4 joint-others"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model):
        probe = t153.preview_import(conn, raw, "joint.pdf")
        (key,) = {u.account_key for u in probe.unconfirmed_accounts}
        with pytest.raises(IngestionError, match="belongs to PAN"):
            t153.preview_import(
                conn, raw, "joint.pdf", account_overrides={key: account_id}
            )
    conn.close()


def test_joint_statement_without_second_holder_pan_allows_hand_entry(tmp_path: Path) -> None:
    from casparser.types import DematOwner

    cfg, conn = t153.setup(tmp_path)
    joint = t153._demat_cas(
        "2026-04-30",
        bo_id="1208160012345678",
        owners=[
            DematOwner(name="Aarav Sharma", PAN=PAN),
            DematOwner(name="Meera Sharma", PAN=""),
        ],
        shares=10,
    )
    t153.import_file(conn, cfg, b"%PDF-1.4 joint-no-pan", "joint.pdf", pan=PAN, cas_model=joint)
    before = t153.active_accounts(conn)
    with t153.client_for(cfg, conn) as client:
        r = t153.manual(
            client,
            pan=OTHER_PAN,
            account_institution="CDSL",
            account_external_id="1208160012345678",
            quantity="4",
            amount="400",
            trade_date="2026-05-10",
        )
        assert r.status_code == 200, r.text
    assert t153.active_accounts(conn) == before
    assert t153.units(conn, HDFC, PAN) == D("14")
    conn.close()


# --- B7: Excel cells without an address and rich inline text -----------------------------


def _workbook(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Trades"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _replace_sheet(base: bytes, xml: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base)) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = xml if info.filename == "xl/worksheets/sheet1.xml" else zin.read(info.filename)
            zout.writestr(info, data)
    return out.getvalue()


def test_xlsx_cells_without_an_address_are_read_left_to_right(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    base = _workbook([["Date", "Ticker", "Type", "Qty", "Price"], ["2026-04-10", "MADEUP", "Buy", 10, 100]])
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c t="inlineStr"><is><t>Date</t></is></c><c t="inlineStr"><is><t>Ticker</t></is></c>'
        b'<c t="inlineStr"><is><t>Type</t></is></c><c t="inlineStr"><is><t>Qty</t></is></c>'
        b'<c t="inlineStr"><is><t>Price</t></is></c></row>'
        b'<row r="2"><c t="inlineStr"><is><t>2026-04-10</t></is></c><c t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c t="inlineStr"><is><t>Buy</t></is></c><c><v>10</v></c><c><v>100</v></c></row>'
        b'</sheetData></worksheet>'
    )
    raw = _replace_sheet(base, sheet)
    plan = analyze_mapping(conn, raw, "no-address.xlsx")
    assert [c["name"] for c in plan["columns"]] == ["Date", "Ticker", "Type", "Qty", "Price"]
    assert (plan["mapping"]["fields"] or plan["mapping"].get("fields")) is not None
    conn.close()


def test_xlsx_formatted_inline_text_last_column_is_not_lost(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    base = _workbook([["Date", "Ticker", "Type", "Qty", "Price", "Charges"], ["2026-04-10", "MADEUP", "Buy", 10, 100, 25], ["2026-04-11", "MADEUP", "Sell", 4, 110, 15]])
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="inlineStr"><is><t>Date</t></is></c><c r="B1" t="inlineStr"><is><t>Ticker</t></is></c>'
        b'<c r="C1" t="inlineStr"><is><t>Type</t></is></c><c r="D1" t="inlineStr"><is><t>Qty</t></is></c>'
        b'<c r="E1" t="inlineStr"><is><t>Price</t></is></c>'
        b'<c r="F1" t="inlineStr"><is><r><t>Charges</t></r></is></c></row>'
        b'<row r="2"><c r="A2" t="inlineStr"><is><t>2026-04-10</t></is></c><c r="B2" t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c r="C2" t="inlineStr"><is><t>Buy</t></is></c><c r="D2"><v>10</v></c><c r="E2"><v>100</v></c><c r="F2"><v>25</v></c></row>'
        b'<row r="3"><c r="A3" t="inlineStr"><is><t>2026-04-11</t></is></c><c r="B3" t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c r="C3" t="inlineStr"><is><t>Sell</t></is></c><c r="D3"><v>4</v></c><c r="E3"><v>110</v></c><c r="F3"><v>15</v></c></row>'
        b'</sheetData></worksheet>'
    )
    raw = _replace_sheet(base, sheet)
    plan = analyze_mapping(conn, raw, "rich.xlsx")
    assert "Charges" in [c["name"] for c in plan["columns"]]
    mapping = t40.unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = t40.preview_mapped(conn, raw, "rich.xlsx", mapping)
    assert [d.event.fees for d in prev.diff_events] == [D("25.00"), D("15.00")]
    conn.close()


def _hand_xlsx(sheet_xml: bytes) -> bytes:
    """A small valid workbook written by hand as zip/XML (no openpyxl base)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>',
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Trades" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>',
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return out.getvalue()


def test_handmade_zip_without_cell_addresses_is_read_by_both_readers(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="inlineStr"><is><t>Date</t></is></c><c t="inlineStr"><is><t>Ticker</t></is></c>'
        b'<c t="inlineStr"><is><t>Type</t></is></c><c t="inlineStr"><is><t>Qty</t></is></c>'
        b'<c t="inlineStr"><is><t>Price</t></is></c></row>'
        b'<row r="2"><c t="inlineStr"><is><t>2026-04-10</t></is></c><c t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c t="inlineStr"><is><t>Buy</t></is></c><c><v>10</v></c><c><v>100</v></c></row>'
        b'</sheetData></worksheet>'
    )
    raw = _hand_xlsx(sheet)
    plan = analyze_mapping(conn, raw, "handmade-no-address.xlsx")
    assert [c["name"] for c in plan["columns"]] == ["Date", "Ticker", "Type", "Qty", "Price"]
    from chavanni.core.ingest.file_guidance import _xlsx_rows, inspect_file

    assert _xlsx_rows(raw) == [["Date", "Ticker", "Type", "Qty", "Price"], ["2026-04-10", "MADEUP", "Buy", "10", "100"]]
    guide = inspect_file(raw, "handmade-no-address.xlsx")
    assert "Date" in guide.columns and guide.other_columns == 1
    conn.close()


def test_handmade_zip_with_formatted_inline_text_keeps_last_column(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="inlineStr"><is><t>Date</t></is></c><c r="B1" t="inlineStr"><is><r><t>Tick</t></r><r><t>er</t></r></is></c>'
        b'<c r="C1" t="inlineStr"><is><t>Type</t></is></c><c r="D1" t="inlineStr"><is><t>Qty</t></is></c>'
        b'<c r="E1" t="inlineStr"><is><t>Price</t></is></c><c r="F1" t="inlineStr"><is><r><t>Charges</t></r></is></c></row>'
        b'<row r="2"><c r="A2" t="inlineStr"><is><t>2026-04-10</t></is></c><c r="B2" t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c r="C2" t="inlineStr"><is><t>Buy</t></is></c><c r="D2"><v>10</v></c><c r="E2"><v>100</v></c><c r="F2"><v>25</v></c></row>'
        b'<row r="3"><c r="A3" t="inlineStr"><is><t>2026-04-11</t></is></c><c r="B3" t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c r="C3" t="inlineStr"><is><t>Sell</t></is></c><c r="D3"><v>4</v></c><c r="E3"><v>110</v></c><c r="F3"><v>15</v></c></row>'
        b'</sheetData></worksheet>'
    )
    raw = _hand_xlsx(sheet)
    plan = analyze_mapping(conn, raw, "handmade-rich.xlsx")
    names = [c["name"] for c in plan["columns"]]
    assert "Ticker" in names and "Charges" in names
    from chavanni.core.ingest.file_guidance import _xlsx_rows, inspect_file

    assert _xlsx_rows(raw)[0] == ["Date", "Ticker", "Type", "Qty", "Price", "Charges"]
    guide = inspect_file(raw, "handmade-rich.xlsx")
    assert "Date" in guide.columns and guide.other_columns == 2
    mapping = t40.unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = t40.preview_mapped(conn, raw, "handmade-rich.xlsx", mapping)
    assert [d.event.fees for d in prev.diff_events] == [D("25.00"), D("15.00")]
    conn.close()


def test_xlsx_merged_title_and_empty_first_column_keep_every_content_column(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="inlineStr"><is><t>Broker Export</t></is></c></row>'
        b'<row r="2"><c r="B2" t="inlineStr"><is><t>Date</t></is></c><c r="C2" t="inlineStr"><is><t>Ticker</t></is></c>'
        b'<c r="D2" t="inlineStr"><is><t>Type</t></is></c><c r="E2" t="inlineStr"><is><t>Qty</t></is></c>'
        b'<c r="F2" t="inlineStr"><is><t>Price</t></is></c><c r="G2" t="inlineStr"><is><t>Charges</t></is></c></row>'
        b'<row r="3"><c r="B3" t="inlineStr"><is><t>2026-04-10</t></is></c><c r="C3" t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c r="D3" t="inlineStr"><is><t>Buy</t></is></c><c r="E3"><v>10</v></c><c r="F3"><v>100</v></c><c r="G3"><v>25</v></c></row>'
        b'<row r="4"><c r="B4" t="inlineStr"><is><t>2026-04-11</t></is></c><c r="C4" t="inlineStr"><is><t>MADEUP</t></is></c>'
        b'<c r="D4" t="inlineStr"><is><t>Sell</t></is></c><c r="E4"><v>4</v></c><c r="F4"><v>110</v></c><c r="G4"><v>15</v></c></row>'
        b'</sheetData><mergeCells count="1"><mergeCell ref="A1:G1"/></mergeCells></worksheet>'
    )
    raw = _hand_xlsx(sheet)
    plan = analyze_mapping(conn, raw, "merged-empty-first.xlsx")
    names = [c["name"] for c in plan["columns"]]
    assert names[0] == "Column 1"
    assert names[1:] == ["Date", "Ticker", "Type", "Qty", "Price", "Charges"]
    mapping = t40.unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = t40.preview_mapped(conn, raw, "merged-empty-first.xlsx", mapping)
    assert [d.event.fees for d in prev.diff_events] == [D("25.00"), D("15.00")]
    from chavanni.core.ingest.file_guidance import _xlsx_rows, inspect_file

    rows = _xlsx_rows(raw)
    assert rows[0] == ["Broker Export"]
    assert rows[1] == ["Date", "Ticker", "Type", "Qty", "Price", "Charges"]
    guide = inspect_file(raw, "merged-empty-first.xlsx")
    assert "Date" in guide.columns and guide.other_columns == 2
    conn.close()


# --- B8: reissued Zerodha duplicates still go through the duplicate check ---------------


def _reissued(conn, cfg, *, extra_new=False):
    old = undo._infy(10, 10, 50) if hasattr(undo, "_infy") else b5._infy(10, 10, 50)
    return old


def test_reissued_zerodha_duplicate_preview_refuses_after_old_import_is_undone(
    tmp_path: Path,
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    first = undo._import(conn, cfg, b5._infy(10, 10, 50), "old.csv")
    old_id = int(conn.execute("SELECT id FROM instruments WHERE isin = 'INE009A01021'").fetchone()[0])
    with undo.write_tx(conn):
        new_id = int(conn.execute("INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INE009A01039', 'INFY')").lastrowid)
        conn.execute(
            "INSERT INTO instrument_links (old_instrument_id, new_instrument_id, old_isin, new_isin, changed_on, source, created_at, moved_rows) VALUES (?, ?, 'INE009A01021', 'INE009A01039', '2025-06-02', 'manual', '2026-01-01', '{}')",
            (old_id, new_id),
        )
    raw = b5._infy(10, 10, 50, isin="INE009A01039")
    prev = b5._preview(conn, raw, "new.csv")
    assert [d.status for d in prev.diff_events] == ["duplicate"] * 3
    undo.reverse_import(conn, first)
    after_undo = list(conn.iterdump())
    with pytest.raises(IngestionError, match="duplicate row changed"):
        undo.commit_import(
            conn, cfg, prev, raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )
    assert list(conn.iterdump()) == after_undo
    conn.close()


def test_one_held_row_matches_one_file_row_and_old_isin_takes_it_first(tmp_path: Path) -> None:
    for order in (0, 1):
        cfg, conn = undo._setup_ledger(tmp_path / f"order{order}")
        undo._import(conn, cfg, undo.tradebook(b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n"), "old.csv")
        old_id = int(conn.execute("SELECT id FROM instruments WHERE isin = 'INE009A01021'").fetchone()[0])
        with undo.write_tx(conn):
            new_id = int(conn.execute("INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INE009A01039', 'INFY')").lastrowid)
            conn.execute(
                "INSERT INTO instrument_links (old_instrument_id, new_instrument_id, old_isin, new_isin, changed_on, source, created_at, moved_rows) VALUES (?, ?, 'INE009A01021', 'INE009A01039', '2025-06-02', 'manual', '2026-01-01', '{}')",
                (old_id, new_id),
            )
        rows = [
            b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n",
            b"INFY,INE009A01039,2025-01-10,NSE,EQ,buy,10,1600.00,\n",
        ]
        if order:
            rows.reverse()
        raw = undo.tradebook(*rows)
        prev = b5._preview(conn, raw, "both.csv")
        assert sorted(d.status for d in prev.diff_events) == ["duplicate", "new"]
        undo.commit_import(
            conn, cfg, prev, raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            conflict_resolutions={d.row_index: "keep_both" for d in prev.diff_events if d.status == "conflict"},
        )
        assert sum(b5._buys(conn)) == Decimal("20")
        conn.close()


# --- B9: an action follows the trades it changed when a link is deleted -----------------


def test_split_entered_while_linked_is_refused_then_deleted_before_unlinking(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, new, "2020-01-10", "10", "1000")
    link_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old, action_kind="ISIN_CHANGE", ex_date="2022-01-01",
            new_isin="INE000A01029", new_instrument_id=new,
        ),
    )
    split_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=new, action_kind="SPLIT", ex_date="2023-01-01",
            ratio_num="2", ratio_den="1",
        ),
    )
    assert {h.instrument_id: h.units for h in compute_holdings(load_ledger(world.conn))} == {new: D("20")}
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    assert str(split_id) in str(exc.value) or "split" in str(exc.value).lower()
    delete_action(world.conn, split_id)
    delete_action(world.conn, link_id)
    assert {h.instrument_id: h.units for h in compute_holdings(load_ledger(world.conn))} == {new: D("10")}
    assert stored_actions(world.conn, new, include_history=False) == []
    world.conn.close()


def test_unlinking_with_trades_on_both_isins_refuses_and_names_the_action(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    world.buy(world.acc_b, new, "2020-02-10", "5", "500")
    link_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old, action_kind="ISIN_CHANGE", ex_date="2022-01-01",
            new_isin="INE000A01029", new_instrument_id=new,
        ),
    )
    split_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old, action_kind="SPLIT", ex_date="2023-01-01",
            ratio_num="2", ratio_den="1",
        ),
    )
    before = list(world.conn.iterdump())
    with pytest.raises(CorporateActionError) as exc:
        delete_action(world.conn, link_id)
    msg = str(exc.value)
    assert "delete" in msg.lower() and "first" in msg.lower()
    assert str(split_id) in msg or "split" in msg.lower()
    assert list(world.conn.iterdump()) == before
    world.conn.close()


# --- B10: sign convention from the whole file -----------------------------------------


def test_mixed_signed_sales_follow_main_per_row(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Type,Ticker,Qty,Amount,Fees\n"
        b"10-Apr-2026,Sell,MADEUP,10,5000,0\n"
        b"11-Apr-2026,Sell,MADEUP,1,-10,10\n"
        b"12-Apr-2026,Sell,MADEUP,1,-5,10\n"
    )
    plan = t40.plan_file(conn, raw, "mixed.csv")
    mapping = t40.unique_mapping(
        plan, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    prev = t40.preview_mapped(conn, raw, "mixed.csv", mapping)
    amounts = [d.event.amount for d in prev.diff_events]
    # main reads the tiny -5 row as net -5 + 10 = 5 because a positive sale exists.
    assert amounts[2] == D("5.00")
    conn.close()


# --- Note 6: new company name validation ------------------------------------------------


def test_edit_new_company_name_is_bounded_and_refuses_controls(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    with world.client() as client:
        saved = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": old, "action_kind": "MERGER", "ex_date": "2024-01-01",
                "ratio_num": "1", "ratio_den": "2", "new_instrument_id": new,
                "new_isin": "INE000A01029",
            },
            headers={"Origin": "https://localhost"},
        )
        assert saved.status_code == 200, saved.text
        aid = saved.json()["id"]
        for bad in ("A" * 3000, "Bad\x00Name"):
            before = list(world.conn.iterdump())
            res = client.put(
                f"/api/corporate-actions/{aid}",
                json={
                    "ex_date": "2024-01-01", "ratio_num": "1", "ratio_den": "2",
                    "new_instrument_id": new, "new_isin": "INE000A01029", "new_name": bad,
                },
                headers={"Origin": "https://localhost"},
            )
            assert res.status_code == 400, (bad[:20], res.text)
            assert list(world.conn.iterdump()) == before
    world.conn.close()


# --- Note 7: a renamed company keeps its own name on the linked holding -----------------


def test_linked_holding_keeps_a_renamed_company_name(tmp_path: Path) -> None:
    world = ca_world.World(tmp_path)
    old = world.instrument(name="Alpha Industries Ltd", isin="INE000A01011")
    new = world.instrument(name="Beta Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old, action_kind="ISIN_CHANGE", ex_date="2025-01-01",
            new_isin="INE000A01029", new_instrument_id=new,
        ),
    )
    holding = next(h for h in compute_holdings(load_ledger(world.conn)) if h.instrument_id == new)
    assert holding.name == "Beta Ltd"
    world.conn.close()


# --- Note 10: a fund with a share account's number gets its own folio -------------------


@pytest.mark.parametrize("cas_first", [False, True])
def test_fund_typed_with_a_share_accounts_number_gets_its_own_folio(
    tmp_path: Path, cas_first: bool
) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        share = t153.manual(client, pan=PAN, account_external_id="12345678", quantity="10", amount="1000")
        assert share.status_code == 200, share.text
        share_id = share.json()["account_id"]
    if cas_first:
        t153.import_file(
            conn, cfg, b"%PDF-1.4 cas-before", "cas.pdf", pan=PAN,
            cas_model=t153._summary_cas("2026-04-30", "12345678", 4, pan=PAN),
        )
    with t153.client_for(cfg, conn) as client:
        r = _fund_manual(client, pan=PAN, account="12345678", qty="4", trade_date="2025-04-10")
        assert r.status_code == 200, r.text
        assert r.json()["account_kind"] == "mf_folio"
        assert r.json()["account_id"] != share_id
        fund_id = r.json()["account_id"]
    if not cas_first:
        t153.import_file(
            conn, cfg, b"%PDF-1.4 cas-after", "cas.pdf", pan=PAN,
            cas_model=t153._summary_cas("2026-04-30", "12345678", 4, pan=PAN),
        )
    fund_accounts = [a for a in t153.active_accounts(conn) if a[1] == "mf_folio"]
    assert len(fund_accounts) == 1 and fund_accounts[0][0] == fund_id
    assert t153.units(conn, FUND, PAN) == D("4")
    conn.close()
