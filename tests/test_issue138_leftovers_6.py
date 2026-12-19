"""Batch 6 of issue #138 leftovers: importing, accounts, forms and texts.

All PANs, names and statements here are made up.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import test_issue40_column_mapping as t40
import test_issue153_manual_account_person as t153
from chavanni.core import clock
from chavanni.core.ingest.accounts import normalize_account_name
from chavanni.core.ingest.models import IngestionError

PAN = t153.PAN
OTHER_PAN = t153.OTHER_PAN
HDFC = t153.HDFC
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


# --------------------------------------------------------------------------------------
# 13. Account names: NFC, dashes in numbers and joiners in Indic/Arabic names.
# --------------------------------------------------------------------------------------


def test_account_names_compare_after_nfc(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        plain = t153.manual(client, account_external_id="Caf\u00e9")
        assert plain.status_code == 200, plain.text
        decomposed = t153.manual(
            client, account_external_id="Cafe\u0301", trade_date="2026-04-11"
        )
        assert decomposed.status_code == 200, decomposed.text
        assert decomposed.json()["account_id"] == plain.json()["account_id"]
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1
    assert accounts[0][3] == "Caf\u00e9"
    conn.close()


@pytest.mark.parametrize("dash", ["\u2010", "\u2011", "\u2013", "\u2014", "\u2212"])
def test_dashes_in_account_numbers_count_as_hyphen(tmp_path: Path, dash: str) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        first = t153.manual(client, account_external_id="AB-12345678")
        assert first.status_code == 200, first.text
        second = t153.manual(
            client,
            account_external_id=f"AB{dash}12345678",
            trade_date="2026-04-11",
        )
        assert second.status_code == 200, second.text
        assert second.json()["account_id"] == first.json()["account_id"]
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1
    # A folio number with a non-breaking hyphen meets the same folio too.
    cfg2, conn2 = t153.setup(tmp_path / "folio")
    with t153.client_for(cfg2, conn2) as client:
        folio = t153.manual(
            client,
            **{**t153.FUND_ENTRY, "account_external_id": f"1234{dash}5678"},
        )
        assert folio.status_code == 200, folio.text
        folio2 = t153.manual(
            client,
            **{
                **t153.FUND_ENTRY,
                "account_external_id": "1234-5678",
                "trade_date": "2026-04-11",
            },
        )
        assert folio2.status_code == 200, folio2.text
        assert folio2.json()["account_id"] == folio.json()["account_id"]
    assert len(t153.active_accounts(conn2)) == 1
    conn.close()
    conn2.close()


def test_joiners_stay_in_indic_and_arabic_names_but_are_ignored_for_matching(
    tmp_path: Path,
) -> None:
    joined_hi = "पिता\u200cजी"
    plain_hi = "पिताजी"
    joined_ar = "م\u200cیر"
    plain_ar = "میر"
    assert normalize_account_name(joined_hi) == joined_hi
    assert normalize_account_name(joined_ar) == joined_ar
    # Outside a name they are still invisible; before/after a space they are removed.
    assert normalize_account_name("\u200cपिता") == "पिता"
    assert normalize_account_name("पिता\u200d जी") == "पिता जी"

    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        first = t153.manual(client, account_external_id=joined_hi)
        assert first.status_code == 200, first.text
        same = t153.manual(
            client, account_external_id=plain_hi, trade_date="2026-04-11"
        )
        assert same.status_code == 200, same.text
        assert same.json()["account_id"] == first.json()["account_id"]
        first_ar = t153.manual(client, account_external_id=joined_ar)
        assert first_ar.status_code == 200, first_ar.text
        same_ar = t153.manual(
            client, account_external_id=plain_ar, trade_date="2026-04-11"
        )
        assert same_ar.status_code == 200, same_ar.text
        assert same_ar.json()["account_id"] == first_ar.json()["account_id"]
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 2
    assert {a[3] for a in accounts} == {joined_hi, joined_ar}
    conn.close()


# --------------------------------------------------------------------------------------
# 3. Hand entries, folios and leading zeros.
# --------------------------------------------------------------------------------------

THIRD_PAN = "ZZZZZ9999Z"
FUND_ISIN = t153.FUND_ISIN
HDFC_FUND_ISIN = t153.HDFC_FUND_ISIN


def _fund_manual(client, *, pan: str = PAN, account: str, isin: str = FUND_ISIN, qty: str = "10", **kw):
    payload = {
        "pan": pan,
        "kind": "mutual_fund",
        "isin": isin,
        "ticker": "",
        "name": "Made Up Fund",
        "account_external_id": account,
        "quantity": qty,
        "price": "100",
        "amount": str(D(qty) * D("100")),
        "fees": "0",
    }
    payload.update(kw)
    return t153.manual(client, **payload)


def test_hand_entry_does_not_move_into_another_fund_houses_folio(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    # This person's HDFC folio 12345678 is known from a CAS.
    t153.import_file(
        conn,
        cfg,
        b"%PDF-1.4 hdfc-folio",
        "hdfc.pdf",
        pan=PAN,
        cas_model=t153._summary_cas(
            "2026-04-30", "12345678", 10, pan=PAN, isin=HDFC_FUND_ISIN
        ),
    )
    hdfc_folio = next(a for a in t153.active_accounts(conn) if a[1] == "mf_folio")
    with t153.client_for(cfg, conn) as client:
        # A PPFAS entry with the same folio number gets its own account.
        r = _fund_manual(client, account="12345678", isin=FUND_ISIN)
        assert r.status_code == 200, r.text
        assert r.json()["account_id"] != hdfc_folio[0]
    # The PPFAS CAS afterwards finds that own account, not the HDFC folio: 10 units, not 20.
    t153.import_file(
        conn,
        cfg,
        b"%PDF-1.4 ppfas-folio",
        "ppfas.pdf",
        pan=PAN,
        cas_model=t153._summary_cas(
            "2026-04-30", "12345678", 10, pan=PAN, isin=FUND_ISIN
        ),
    )
    assert t153.units(conn, FUND_ISIN, PAN) == D("10")
    assert t153.units(conn, HDFC_FUND_ISIN, PAN) == D("10")
    assert len(t153.active_accounts(conn)) == 2
    conn.close()


def test_exact_folio_wins_for_a_fund_and_a_similar_broker_account_asks_for_a_share(
    tmp_path: Path,
) -> None:
    cfg, conn = t153.setup(tmp_path)
    t153.import_file(
        conn,
        cfg,
        b"%PDF-1.4 exact-folio",
        "folio.pdf",
        pan=PAN,
        cas_model=t153._summary_cas("2026-04-30", "12345678", 10, pan=PAN),
    )
    folio_id = next(a[0] for a in t153.active_accounts(conn) if a[1] == "mf_folio")
    with t153.client_for(cfg, conn) as client:
        made = t153.manual(
            client, pan=PAN, account_external_id="0012345678", quantity="10", amount="1000"
        )
        assert made.status_code == 200, made.text
        broker_id = made.json()["account_id"]
        # For a fund, the exact folio number wins and nothing is refused.
        exact = _fund_manual(client, account="12345678")
        assert exact.status_code == 200, exact.text
        assert exact.json()["account_id"] == folio_id
        # For a share, the broker account with the same digits apart from leading zeros is asked
        # about, never used silently.
        before = t153.counts(conn)
        share = t153.manual(
            client, pan=PAN, account_external_id="12345678", quantity="4", amount="400"
        )
        assert share.status_code == 400, share.text
        detail = share.json()["detail"]
        assert "similar number" in detail and "Pick the right one" in detail
        assert t153.counts(conn) == before
        assert t153.units(conn, HDFC, PAN) == D("10")
        assert broker_id != folio_id
    conn.close()


def test_second_person_hand_folio_asks_before_saving_into_joint_folio(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        first = _fund_manual(client, account="12345678", qty="10")
        assert first.status_code == 200, first.text
        folio_id = first.json()["account_id"]
        before = t153.counts(conn)
        second = _fund_manual(client, pan=OTHER_PAN, account="12345678", qty="4")
        assert second.status_code == 409, second.text
        detail = second.json()["detail"]
        assert detail["code"] == "shared_folio"
        assert "already there for PAN ******234F" in detail["message"]
        assert "joint folio is entered once" in detail["message"]
        assert "Add this entry to it?" in detail["message"]
        assert t153.counts(conn) == before
        confirmed = _fund_manual(
            client,
            pan=OTHER_PAN,
            account="12345678",
            qty="4",
            confirm_shared_folio=True,
            trade_date="2026-04-11",
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["account_id"] == folio_id
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1 and accounts[0][0] == folio_id
    assert conn.execute("SELECT holding_pattern FROM accounts WHERE id = ?", (folio_id,)).fetchone()[0] == "joint"
    assert t153.units(conn, FUND_ISIN, PAN) == D("14")
    assert t153.units(conn, FUND_ISIN, OTHER_PAN) == D("0")
    conn.close()


# --------------------------------------------------------------------------------------
# 4. A third person and a joint demat account.
# --------------------------------------------------------------------------------------


def _joint_demat(owners, shares: int = 10):
    from casparser.enums import FileType
    from casparser.types import (
        DematAccount,
        Equity,
        InvestorInfo,
        NSDLCASData,
        StatementPeriod,
    )

    bo_id = "1208160012345678"
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": "2026-04-30"}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Joint Demat",
                type="CDSL Demat Account",
                dp_id=bo_id[:8],
                client_id=bo_id[8:],
                folios=1,
                balance=D(shares) * D("100"),
                owners=owners,
                equities=[
                    Equity(
                        name="HDFC Bank Ltd",
                        isin=HDFC,
                        num_shares=D(shares),
                        price=D("100"),
                        value=D(shares) * D("100"),
                        symbol="HDFCBANK",
                        exchange="NSE",
                    )
                ],
                mutual_funds=[],
                bonds=[],
            )
        ],
    )


def test_third_person_cannot_type_a_joint_demat_number(tmp_path: Path) -> None:
    from casparser.types import DematOwner

    cfg, conn = t153.setup(tmp_path)
    joint = _joint_demat(
        [
            DematOwner(name="Aarav Sharma", PAN=PAN),
            DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
        ]
    )
    t153.import_file(conn, cfg, b"%PDF-1.4 joint", "joint.pdf", pan=PAN, cas_model=joint)
    before = t153.counts(conn)
    with t153.client_for(cfg, conn) as client:
        refused = t153.manual(
            client,
            pan=THIRD_PAN,
            account_institution="CDSL",
            account_external_id="1208160012345678",
            quantity="4",
            amount="400",
            trade_date="2026-05-10",
        )
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert "joint account" in detail
        assert "not a holder" in detail
        assert t153.counts(conn) == before
        # A real holder can still enter a row by hand into the joint account.
        holder = t153.manual(
            client,
            pan=OTHER_PAN,
            account_institution="CDSL",
            account_external_id="1208160012345678",
            quantity="4",
            amount="400",
            trade_date="2026-05-11",
        )
        assert holder.status_code == 200, holder.text
    # A file of a third person keeps working as before, but the preview says they are not a holder.
    raw = t153.chavanni(
        t153.equity_row("1208160012345678", THIRD_PAN, "4", "2026-05-10", institution="CDSL"),
        header=t153.csv_header(institution=True),
    )
    prev = t153.preview_import(conn, raw, "third.csv")
    assert any("not a holder" in w for w in prev.warnings), prev.warnings
    conn.close()


# --------------------------------------------------------------------------------------
# 5. Linking a joint statement that names the second holder to the first holder's account.
# --------------------------------------------------------------------------------------


def test_joint_statement_listing_both_holders_can_be_linked_to_first_holders_account(
    tmp_path: Path,
) -> None:
    from casparser.types import DematOwner

    cfg, conn = t153.setup(tmp_path)
    # The first holder's demat account already exists and holds 10 shares.
    raw_buy = t153.chavanni(
        t153.equity_row("1208160012345678", PAN, "10", "2025-01-10", institution="CDSL"),
        header=t153.csv_header(institution=True),
    )
    t153.import_file(conn, cfg, raw_buy, "first.csv", pan=PAN)
    (account_id,) = next(a[0] for a in t153.active_accounts(conn) if a[1] == "demat"),
    # The joint statement lists the second holder first (so its file names that PAN), and both
    # holders' PANs are on it.
    joint = _joint_demat(
        [
            DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
            DematOwner(name="Aarav Sharma", PAN=PAN),
        ],
        shares=12,
    )
    raw = b"%PDF-1.4 joint-other-first"
    from unittest.mock import patch

    with patch(
        "chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=joint
    ):
        probe = t153.preview_import(conn, raw, "joint.pdf")
        (key,) = {u.account_key for u in probe.unconfirmed_accounts}
        prev = t153.preview_import(
            conn, raw, "joint.pdf", account_overrides={key: account_id}
        )
    assert any("12" in str(d.reason) or d.status in ("new", "duplicate") for d in prev.diff_events)
    assert not any("belongs to another PAN" in w for w in prev.warnings), prev.warnings
    conn.close()


# --------------------------------------------------------------------------------------
# 2. A tiny sale shown as a negative amount, when the file shows all sales as negative.
# --------------------------------------------------------------------------------------


def test_tiny_negative_sale_follows_the_files_negative_sales_convention(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(
        conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd"
    )
    raw = (
        b"Date,Type,Ticker,Qty,Amount,Fees\n"
        b"10-Apr-2026,Sell,MADEUP,4,-10390,10\n"
        b"11-Apr-2026,Sell,MADEUP,1,-5,10\n"
    )
    plan = t40.plan_file(conn, raw, "signed.csv")
    mapping = t40.unique_mapping(
        plan, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    prev = t40.preview_mapped(conn, raw, "signed.csv", mapping)
    amounts = [d.event.amount for d in prev.diff_events]
    assert amounts == [D("10400.00"), D("15.00")]
    # With no other sale to show the convention, a negative amount is a net amount: -3 + 10 = 7.
    tiny = (
        b"Date,Type,Ticker,Qty,Amount,Fees\n"
        b"10-Apr-2026,Sell,MADEUP,1,-3,10\n"
    )
    plan_tiny = t40.plan_file(conn, tiny, "tiny.csv")
    mapping_tiny = t40.unique_mapping(
        plan_tiny, kind="shares_etf", account_name="Broker", amount_basis="after_charges"
    )
    event_tiny = t40.preview_mapped(conn, tiny, "tiny.csv", mapping_tiny).diff_events[0].event
    assert event_tiny.amount == D("7.00")
    conn.close()


# --------------------------------------------------------------------------------------
# 8. All charges zero: no before/after question.
# --------------------------------------------------------------------------------------


def test_all_zero_charges_do_not_ask_before_or_after(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(
        conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd"
    )
    raw = (
        b"Date,Type,Ticker,Qty,Price,Amount,Fees\n"
        b"2026-04-10,Buy,MADEUP,10,100,1000,0\n"
        b"2026-04-11,Sell,MADEUP,4,110,440,0\n"
    )
    plan = t40.plan_file(conn, raw, "zero.csv")
    question = plan["questions"]["amount_basis"]
    assert question["needed"] is False, question
    mapping = t40.unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = t40.preview_mapped(conn, raw, "zero.csv", mapping)
    assert prev.new_count == 2
    assert [d.event.amount for d in prev.diff_events] == [D("1000.00"), D("440.00")]
    conn.close()


# --------------------------------------------------------------------------------------
# 9. Wide Excel sheets, invalid row references and a "Symbol" heading that is not Zerodha.
# --------------------------------------------------------------------------------------


def _xlsx_bytes(rows: list[list[object]], title: str = "Trades") -> bytes:
    import io

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = title
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _xlsx_with_sheet_xml(raw: bytes, sheet_xml: bytes) -> bytes:
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as zin, zipfile.ZipFile(
        out, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            data = sheet_xml if info.filename == "xl/worksheets/sheet1.xml" else zin.read(info.filename)
            zout.writestr(info, data)
    return out.getvalue()


def test_very_wide_xlsx_reads_only_used_columns_and_limits_them(tmp_path: Path) -> None:
    import time

    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(conn, kind="equity", isin=t40.REL, ticker="MADEUP", name="Made Up Ltd")
    base = _xlsx_bytes([["Date", "Ticker"], ["2026-04-10", "MADEUP"]])
    # 5,000 rows each with an empty styled cell far to the right (column XFD).
    rows_xml = [
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Date</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Ticker</t></is></c></row>'
    ]
    for i in range(2, 5002):
        rows_xml.append(
            f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>2026-04-10</t></is></c>'
            f'<c r="B{i}" t="inlineStr"><is><t>MADEUP</t></is></c>'
            f'<c r="XFD{i}"/></row>'
        )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(rows_xml)}</sheetData></worksheet>"
    ).encode()
    raw = _xlsx_with_sheet_xml(base, sheet)
    start = time.monotonic()
    plan = t40.plan_file(conn, raw, "wide-blank.xlsx")
    assert time.monotonic() - start < 5.0
    assert [c["name"] for c in plan["columns"]] == ["Date", "Ticker"]
    # More than 256 columns that actually have values are refused with a clear message.
    wide = _xlsx_bytes(
        [
            [f"Col {i}" for i in range(1, 301)],
            [i for i in range(1, 301)],
        ]
    )
    from chavanni.core.ingest.models import IngestionError

    with pytest.raises(IngestionError, match="more than 256 columns"):
        t40.plan_file(conn, wide, "too-wide.xlsx")
    with pytest.raises(IngestionError, match="more than 256 columns"):
        t40.preview_mapped(conn, wide, "too-wide.xlsx", {})
    conn.close()


def test_xlsx_row_reference_like_2e7_is_refused_quickly(tmp_path: Path) -> None:
    import time

    from chavanni.core.ingest.models import IngestionError

    cfg, conn = t40.setup(tmp_path)
    base = _xlsx_bytes([["Date", "Ticker"], ["2026-04-10", "MADEUP"]])
    for row_ref, cell_ref in [("2e7", None), ("2e7", "A2e7")]:
        if cell_ref:
            data_row = (
                f'<row r="{row_ref}"><c r="{cell_ref}" t="inlineStr"><is><t>MADEUP</t></is></c></row>'
            )
        else:
            data_row = (
                f'<row r="{row_ref}"><c t="inlineStr"><is><t>2026-04-10</t></is></c>'
                '<c t="inlineStr"><is><t>MADEUP</t></is></c></row>'
            )
        sheet = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Date</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Ticker</t></is></c></row>'
            f"{data_row}</sheetData></worksheet>"
        ).encode()
        raw = _xlsx_with_sheet_xml(base, sheet)
        start = time.monotonic()
        with pytest.raises(IngestionError, match="invalid row number|invalid cell reference"):
            t40.plan_file(conn, raw, "row-2e7.xlsx")
        assert time.monotonic() - start < 2.0
        with pytest.raises(IngestionError, match="invalid row number|invalid cell reference"):
            t40.preview_import(conn, raw, "row-2e7.xlsx")
    conn.close()


def test_excel_with_symbol_heading_is_not_a_zerodha_tradebook_without_its_columns(
    tmp_path: Path,
) -> None:
    from chavanni.core.ingest.file_guidance import is_unknown_file_error

    cfg, conn = t40.setup(tmp_path)
    raw = _xlsx_bytes(
        [
            ["Symbol", "Order date", "Side", "Buy Qty", "Sell Qty"],
            ["MADEUP", "2026-04-10", "Buy", 10, ""],
        ]
    )
    with pytest.raises(IngestionError) as exc:
        t40.preview_import(conn, raw, "generic.xlsx")
    assert is_unknown_file_error(exc.value), str(exc.value)
    conn.close()


# --------------------------------------------------------------------------------------
# 6. A Chavanni CSV whose PAN is corrected at commit and an equal row is already there.
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("wrong_pan_first", [False, True])
def test_chavanni_csv_pan_corrected_at_commit_with_an_equal_row_there(
    tmp_path: Path, wrong_pan_first: bool
) -> None:
    cfg, conn = t153.setup(tmp_path)
    header = t153.csv_header()
    raw_existing = t153.chavanni(t153.equity_row("HOME-1", PAN, "5", "2026-04-10"))
    t153.import_file(conn, cfg, raw_existing, "existing.csv", pan=PAN)
    row_ok = t153.equity_row("HOME-1", PAN, "5", "2026-04-10")
    row_wrong = t153.equity_row("HOME-1", OTHER_PAN, "5", "2026-04-10")
    rows = (row_wrong, row_ok) if wrong_pan_first else (row_ok, row_wrong)
    raw = t153.chavanni(*rows, header=header)
    prev = t153.preview_import(conn, raw, "two-blocks.csv")
    # Correct the wrong PAN only at commit, without a new preview.
    confirmations = {
        u.account_key: (PAN if u.account_key.endswith(f"@{OTHER_PAN}") else PAN)
        for u in prev.unconfirmed_accounts
    }
    result = t153.commit_import(conn, cfg, prev, raw, pan_confirmations=confirmations)
    # The existing row is kept and the file's second equal row is added: 10 units, not 5 or 15.
    assert t153.units(conn, HDFC, PAN) == D("10")
    assert result.inserted_events == 1
    conn.close()


# --------------------------------------------------------------------------------------
# 11. Undo refusals name the import to undo first.
# --------------------------------------------------------------------------------------


def test_undo_refusal_names_the_import_to_undo_first(tmp_path: Path) -> None:
    import test_import_undo_origins as undo

    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, undo.tradebook(b"RELIANCE,INE002A01018,2025-03-10,NSE,EQ,buy,10,1000.00,\n"), "f1.csv")
    again = undo._import(
        conn, cfg, undo.tradebook(b"RELIANCE,INE002A01018,2025-03-10,NSE,EQ,buy,10,1000.00,\n") + b"\n", "f2.csv"
    )
    conn.execute("DELETE FROM import_commits WHERE import_file_id = ?", (again,))
    conn.execute("DELETE FROM saved_records WHERE scope = ?", (f"commits:{again}",))
    before = list(conn.iterdump())
    with pytest.raises(IngestionError) as exc:
        undo.reverse_import(conn, 1)
    msg = str(exc.value)
    assert "no saved copy" in msg
    assert f"Undo import #{again} first" not in msg
    assert "Nothing was changed" in msg
    assert list(conn.iterdump()) == before
    conn.close()


# --------------------------------------------------------------------------------------
# 12. An archive whose ISIN link date differs from its action's date.
# --------------------------------------------------------------------------------------


def test_archive_with_a_link_date_different_from_its_action_date_is_refused(tmp_path: Path) -> None:
    import csv
    import io
    import zipfile

    import ca_world
    from chavanni.core.ingest.pipeline import preview_import
    from chavanni.core.ledger.corporate_actions import create_action, parse_draft
    from chavanni.core.ledger_export import export_ledger_archive

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2025-01-01",
            new_isin="INE000A01012",
            new_instrument_id=new,
        ),
    )
    archive = export_ledger_archive(world.conn)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    rows = list(csv.reader(io.StringIO(files["instrument_links.csv"].decode())))
    col = rows[0].index("changed_on")
    rows[1][col] = "2025-01-02"
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    files["instrument_links.csv"] = buf.getvalue().encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    with pytest.raises(IngestionError, match="link date differs"):
        preview_import(world.conn, out.getvalue(), "damaged.zip")
    world.conn.close()


# --------------------------------------------------------------------------------------
# 14. Forms and texts for mergers, demergers and ISIN changes.
# --------------------------------------------------------------------------------------


def test_demerger_with_nothing_filled_and_a_name_without_an_isin_are_refused() -> None:
    from chavanni.core.ledger.corporate_actions import CorporateActionError, parse_draft

    with pytest.raises(CorporateActionError, match="name the new company"):
        parse_draft(instrument_id=1, action_kind="DEMERGER", ex_date="2024-01-01")
    for kind in ("MERGER", "DEMERGER"):
        with pytest.raises(CorporateActionError, match="needs an ISIN"):
            parse_draft(
                instrument_id=1,
                action_kind=kind,
                ex_date="2024-01-01",
                new_name="New Company Ltd",
                new_cost_pct="25" if kind == "DEMERGER" else None,
            )


def test_edit_applies_a_new_company_name_and_refuses_clearing_the_isin(tmp_path: Path) -> None:
    import ca_world

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    with world.client() as client:
        saved = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": old,
                "action_kind": "MERGER",
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "2",
                "new_instrument_id": new,
                "new_isin": "INE000A01029",
            },
            headers={"Origin": "https://localhost"},
        )
        assert saved.status_code == 200, saved.text
        aid = saved.json()["id"]
        renamed = client.put(
            f"/api/corporate-actions/{aid}",
            json={
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "2",
                "new_instrument_id": new,
                "new_isin": "INE000A01029",
                "new_name": "Renamed Ltd",
            },
            headers={"Origin": "https://localhost"},
        )
        assert renamed.status_code == 200, renamed.text
        assert conn_name(world.conn, new) == "Renamed Ltd"
        live_id = renamed.json()["id"]
        before = list(world.conn.iterdump())
        cleared = client.put(
            f"/api/corporate-actions/{live_id}",
            json={"ex_date": "2024-01-01", "ratio_num": "1", "ratio_den": "2"},
            headers={"Origin": "https://localhost"},
        )
        assert cleared.status_code == 400, cleared.text
        detail = cleared.json()["detail"]
        assert "new company needs an ISIN" in detail and "can't clear" in detail
        assert list(world.conn.iterdump()) == before
    world.conn.close()


def conn_name(conn, instrument_id: int) -> str:
    return str(
        conn.execute("SELECT name FROM instruments WHERE id = ?", (instrument_id,)).fetchone()[0]
    )


def test_delete_demerger_preview_says_the_new_companys_holding_disappears(tmp_path: Path) -> None:
    import ca_world
    from chavanni.core.ledger.corporate_actions import create_action, parse_draft

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    aid = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=new,
            new_cost_pct="40",
        ),
    )
    with world.client() as client:
        res = client.get(f"/api/corporate-actions/{aid}/delete-preview")
    assert res.status_code == 200, res.text
    warnings = " ".join(res.json()["warnings"])
    assert "removes the new company's holding" in warnings
    assert "New Ltd" in warnings
    world.conn.close()


def test_merge_kind_wording_and_fraction_wording(tmp_path: Path) -> None:
    import ca_world
    from chavanni.core.ledger.corporate_actions import (
        CorporateActionError,
        create_action,
        parse_draft,
    )

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    fund = world.instrument("mutual_fund", name="A Fund", isin="INF000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    with pytest.raises(CorporateActionError) as exc:
        create_action(
            world.conn,
            parse_draft(
                instrument_id=old,
                action_kind="MERGER",
                ex_date="2024-01-01",
                ratio_num="1",
                ratio_den="1",
                new_instrument_id=fund,
            ),
        )
    msg = str(exc.value)
    assert "a equity" not in msg and "mutual_fund" not in msg
    assert "share" in msg and "mutual fund" in msg
    # A merger that gives less than one new share for the units held says the old shares
    # close with an unknown cash value (plural verb).
    child = world.instrument(name="Child Ltd", isin="INE000A01039")
    old2 = world.instrument(name="Old Two Ltd", isin="INE000A01047")
    world.buy(world.acc_a, old2, "2020-01-10", "5", "500")
    with world.client() as client:
        res = client.post(
            "/api/corporate-actions/preview",
            json={
                "instrument_id": old2,
                "action_kind": "MERGER",
                "ex_date": "2024-01-01",
                "ratio_num": "1",
                "ratio_den": "10",
                "new_instrument_id": child,
                "new_isin": "INE000A01039",
            },
            headers={"Origin": "https://localhost"},
        )
    assert res.status_code == 200, res.text
    warnings = " ".join(res.json()["warnings"])
    assert "The old shares close with an unknown cash value." in warnings, warnings
    assert "closes with" not in warnings
    world.conn.close()


def test_linked_holding_keeps_the_better_company_name(tmp_path: Path) -> None:
    import ca_world
    from chavanni.core.ledger.corporate_actions import create_action, parse_draft
    from chavanni.core.ledger.engine import compute_holdings, load_ledger

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Alpha Industries Ltd", isin="INE000A01011")
    new = world.instrument(name="ALPHA", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "10", "1000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2025-01-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    ledger = load_ledger(world.conn)
    holding = next(h for h in compute_holdings(ledger) if h.instrument_id == new)
    assert holding.name == "Alpha Industries Ltd"
    assert conn_name(world.conn, new) == "Alpha Industries Ltd"
    world.conn.close()


def test_split_entered_while_linked_stays_visible_and_deletable_after_unlinking(
    tmp_path: Path,
) -> None:
    import ca_world
    from chavanni.core.ledger.corporate_actions import (
        create_action,
        delete_action,
        parse_draft,
        stored_actions,
    )
    from chavanni.core.ledger.engine import compute_holdings, load_ledger

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    link_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2022-01-01",
            new_isin="INE000A01029",
            new_instrument_id=new,
        ),
    )
    split_id = create_action(
        world.conn,
        parse_draft(
            instrument_id=new,
            action_kind="SPLIT",
            ex_date="2023-01-01",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    held_while_linked = {
        h.instrument_id: h.units for h in compute_holdings(load_ledger(world.conn))
    }
    assert held_while_linked.get(new) == D("200")
    delete_action(world.conn, link_id)
    held_after = {
        h.instrument_id: h.units for h in compute_holdings(load_ledger(world.conn))
    }
    assert held_after.get(old) == D("200")
    assert [a["id"] for a in stored_actions(world.conn, old, include_history=False)] == [split_id]
    delete_action(world.conn, split_id)
    held_deleted = {
        h.instrument_id: h.units for h in compute_holdings(load_ledger(world.conn))
    }
    assert held_deleted.get(old) == D("100")
    world.conn.close()


def test_merger_or_demerger_side_note_is_not_on_both_holdings_in_one_view(
    tmp_path: Path,
) -> None:
    import ca_world
    from chavanni.core.ledger.corporate_actions import create_action, parse_draft

    world = ca_world.World(tmp_path)
    old = world.instrument(name="Parent Ltd", isin="INE000A01011")
    child = world.instrument(name="Child Ltd", isin="INE000A01029")
    world.buy(world.acc_a, old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="DEMERGER",
            ex_date="2024-01-01",
            ratio_num="1",
            ratio_den="2",
            new_instrument_id=child,
            new_cost_pct="40",
        ),
    )
    with world.client() as client:
        rows = {
            h["instrument_id"]: h for h in client.get("/api/holdings").json()
        }
    for iid in (old, child):
        row = rows[iid]
        codes = {r["code"] for r in row["quality"]["reasons"]}
        assert "corporate_action_side" not in codes, (iid, row["quality"])
        assert "merger" not in (row.get("xirr_note") or "").lower(), row.get("xirr_note")
    world.conn.close()
