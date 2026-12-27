"""Files that were read wrongly, refused or read in part without a word (issue #265).

All PANs, names, folios and statements are made up.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.ingest.file_guidance import (
    SUPPORTED_FORMATS,
    UnknownFileError,
    decode_csv_text,
)
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.csv_guard import decode_head_text
from chavanni.core.ingest.parsers.mapped import analyze_mapping
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ingest.recipes.store import set_recipe_enabled
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.review_queue import submit_external_file
from chavanni.core.settings import create_mcp_token
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.support.app import client_for
from tests.support.mfcentral_pdf_builder import (
    SyntheticScheme,
    SyntheticTxn,
    build_mfcentral_detailed_pdf,
)
from tests.support.statement_import_helpers import (
    CHAV_HEADER,
    INFY,
    PAN,
    REL,
    ZERODHA_HEADER,
    setup,
)

ORIGIN = {"Origin": "https://localhost"}
BS_FILE = (
    f"Dt,Company,ISIN No,B/S,Qty,Rate,Amt\n05-01-2026,Reliance,{REL},B,10,100,1000\n"
    f"16-01-2026,Reliance,{REL},S,4,110,440\n"
).encode()


@pytest.fixture
def db(tmp_path: Path):
    cfg, conn = setup(tmp_path)
    yield cfg, conn
    conn.close()


def _fields(conn, raw: bytes) -> dict[str, str]:
    mapping = analyze_mapping(conn, raw, "trades.csv")["mapping"]
    return dict(zip(mapping["columns"], mapping["fields"], strict=True))


# 1. Buy or sell column ------------------------------------------------------------------------


@pytest.mark.parametrize("heading", ["B/S", "Way"])
def test_a_buy_or_sell_column_is_found_by_heading_or_by_its_words(db, heading: str) -> None:
    raw = BS_FILE.replace(b"B/S", heading.encode())
    assert _fields(db[1], raw)[heading] == "type"


@pytest.mark.parametrize("word", ["B", "SIP"])
def test_a_column_with_one_word_is_not_taken_for_buy_or_sell(db, word: str) -> None:
    raw = BS_FILE.replace(b"B/S", b"Way").replace(b",S,", b",B,").replace(b",B,", b",%b," % word.encode())
    assert _fields(db[1], raw)["Way"] == "ignore"


def test_reading_every_row_as_a_purchase_warns_about_a_column_that_says_sell(db) -> None:
    mapping = dict(analyze_mapping(db[1], BS_FILE, "trades.csv")["mapping"])
    mapping["fields"] = ["ignore" if f == "type" else f for f in mapping["fields"]]
    mapping.update(
        kind="shares_etf", account_name="Broker", type_source="all_purchases", date_order="dmy"
    )
    with_bonus = BS_FILE + f"17-01-2026,Reliance,{REL},Bonus,1,0,0\n".encode()
    for raw in (BS_FILE, with_bonus):
        warnings = analyze_mapping(db[1], raw, "trades.csv", mapping=mapping)["warnings"]
        assert any("B/S" in w and "sales" in w for w in warnings)

    only_buys = BS_FILE.replace(b",S,", b",B,")
    warnings = analyze_mapping(db[1], only_buys, "trades.csv", mapping=mapping)["warnings"]
    assert not any("sales" in w for w in warnings)


# 2. Broker reports with a recipe ---------------------------------------------------------------


def test_guidance_names_the_broker_reports_that_are_turned_on(db) -> None:
    def names() -> set[str]:
        with pytest.raises(UnknownFileError) as caught:
            preview_import(db[1], b"Foo,Bar\n1,2\n", "other.csv")
        return {f["name"] for f in caught.value.detail()["supported_formats"]}

    assert {
        "Groww Stocks Order History",
        "Kuvera Mutual Fund Trades",
        "Upstox Equity Tradebook",
        *(f.name for f in SUPPORTED_FORMATS),
    } <= names()
    set_recipe_enabled(db[1], "groww_stocks_order_history", False)
    assert "Groww Stocks Order History" not in names()


# 3. A Chavanni CSV that a spreadsheet saved again ----------------------------------------------

ROWS = CHAV_HEADER + f"Broker-1,{PAN},equity,{REL},,Café Ltd,BUY,2026-01-05,10,1500.50,15005,0\n"


@pytest.mark.parametrize(
    ("raw", "asks_to_check_names"),
    [
        (ROWS.replace(",", ";").encode("utf-8-sig"), False),
        (ROWS.replace(",", "\t").encode("utf-16"), False),
        (ROWS.encode("utf-16"), False),
        (ROWS.encode("cp1252"), True),
        (ROWS.replace("\n", "\r").encode(), False),
    ],
    ids=["semicolons", "unicode-text", "utf-16", "windows-1252", "old-mac-lines"],
)
def test_a_chavanni_csv_saved_by_a_spreadsheet_is_read_the_same(
    db, raw: bytes, asks_to_check_names: bool
) -> None:
    preview = preview_import(db[1], raw, "mine.csv")
    assert preview.source_kind == "chavanni_csv"
    (row,) = preview.diff_events
    assert (row.instrument_name, row.quantity, row.price) == (
        "Café Ltd",
        Decimal("10"),
        Decimal("1500.50"),
    )
    assert any("UTF-8" in w for w in preview.warnings) is asks_to_check_names


def test_a_brokers_semicolon_file_is_not_taken_for_a_chavanni_csv(db) -> None:
    raw = f"trade_date;name;Side;quantity;price\n2026-01-05;Reliance {REL};SELL;10;100\n".encode()
    with pytest.raises(UnknownFileError):
        preview_import(db[1], raw, "broker.csv")


@pytest.mark.parametrize(
    ("before", "after"),
    [("2026-01-05", "05-01-2026"), ("Broker-1", "1.20816E+15"), ("1500.50", "1500,50")],
)
def test_values_a_spreadsheet_changed_are_named(db, before: str, after: str) -> None:
    with pytest.raises(IngestionError) as caught:
        preview_import(db[1], ROWS.replace(",", ";").replace(before, after).encode(), "mine.csv")
    assert "line 2" in str(caught.value)
    assert after in str(caught.value)


# 4 and 5. MFCentral ----------------------------------------------------------------------------


def _mfcentral(*extra: SyntheticTxn, closing: str | None = "100.000") -> bytes:
    scheme = SyntheticScheme(
        amc="PPFAS Mutual Fund",
        folio="10293847/01",
        header_lines=[
            "Parag Parikh Flexi Cap Fund - Direct Plan - Growth (Advisor: DIRECT) ISIN: INF879O01027"
        ],
        opening="0.000",
        txns=[
            SyntheticTxn(
                date="10-Jan-2024",
                description="Purchase - SIP",
                amount="10,000.00",
                units="100.000",
                nav="100.0000",
                balance="100.000",
            ),
            *extra,
        ],
        closing=closing,
        nav_date="31-Dec-2024",
        nav_value="160.0000",
        val_date="31-Dec-2024",
        val_value="16,000.00",
    )
    return build_mfcentral_detailed_pdf([scheme])


def test_rejected_instalments_without_figures_add_no_warning(db) -> None:
    rejected = [
        SyntheticTxn(date=day, description="*** SIP Rejected - Insufficient Balance ***")
        for day in ("10-Feb-2024", "10-Mar-2024")
    ]
    plain = preview_import(db[1], _mfcentral(), "mf.pdf")
    preview = preview_import(db[1], _mfcentral(*rejected), "mf.pdf")
    assert preview.warnings == plain.warnings
    assert preview.new_count == plain.new_count


def test_a_scheme_cut_short_says_that_transactions_may_be_missing(db) -> None:
    def cut_short(raw: bytes) -> bool:
        warnings = preview_import(db[1], raw, "mf.pdf").warnings
        return any("no closing balance for Parag Parikh" in w for w in warnings)

    assert cut_short(_mfcentral(closing=None))
    assert not cut_short(_mfcentral())


# 6. An unknown file in To review ---------------------------------------------------------------


def test_an_unknown_file_in_to_review_can_be_fetched_matched_and_undone(db) -> None:
    cfg, conn = db
    token_id, _, _ = create_mcp_token(conn, "Uploader", permissions=("submit",))
    submit_external_file(
        conn,
        cfg,
        raw_bytes=BS_FILE,
        filename="trades.csv",
        producer=f"mcp_token:{token_id}",
        producer_label="Uploader",
        token_id=token_id,
        channel="direct",
    )
    client = TestClient(create_app(cfg), base_url="https://localhost")
    assert client.get("/api/review-items/1/file").status_code in (401, 403)
    client.cookies.set(session_cookie_name(cfg), create_session(conn, scope="full").session_id)

    refused = client.post("/api/review-items/1/preview", json={}, headers=ORIGIN)
    assert (refused.status_code, refused.json()["code"]) == (400, "column_mapping_required")
    fetched = client.get("/api/review-items/1/file")
    assert fetched.content == BS_FILE
    assert fetched.headers["content-type"] == "application/octet-stream"
    assert fetched.headers["content-disposition"].startswith("attachment")

    mapping = dict(analyze_mapping(conn, BS_FILE, "trades.csv")["mapping"])
    mapping.update(kind="shares_etf", account_name="Broker", date_order="dmy")
    preview = preview_import(conn, BS_FILE, "trades.csv", mapping=mapping)
    pans = {u.account_key: PAN for u in preview.unconfirmed_accounts}
    result = commit_import(conn, cfg, preview, BS_FILE, pan_confirmations=pans)

    item = client.get("/api/review-items/1").json()
    assert item["state"] == "applied"
    assert item["applied_result"]["import_file_id"] == result.import_file_id
    assert client.get("/api/review-items/1/file").status_code == 404
    undone = client.post("/api/review-items/1/undo", headers=ORIGIN)
    assert undone.json()["applied_result"]["undo"]["reversed_events"] == 2


# 7. Numbers out of range -------------------------------------------------------------------------


def _tradebook(quantity: str, price: str = "10") -> bytes:
    row = f"INFY,{INFY},2026-01-05,NSE,EQ,buy,{quantity},{price},T1\n"
    return (ZERODHA_HEADER + row).encode()


def _dpc9(units: str) -> bytes:
    return (
        f"01~12081600~1208160012345678~{PAN}~01012026~31032026\n"
        f"02~{INFY}~INFOSYS LTD~S1~0~EQ\n"
        "03~01012026~Opening Balance~~~10.000\n"
        f"04~05022026~MOVE Txn:1~C~{units}~15.000~~~~\n"
        "05~31032026~Closing Balance~~~15.000\n"
    ).encode()


@pytest.mark.parametrize(
    ("filename", "raw", "message"),
    [
        # An account number in the units column.
        ("t.csv", _tradebook("1208160012345678"), "quantity for INFY on 2026-01-05"),
        ("d.txt", _dpc9("1208160012345678"), "quantity for INFOSYS LTD on 2026-02-05"),
        # Each number fits, but quantity times price doesn't.
        ("t.csv", _tradebook("100000000000000"), "amount for INFY on 2026-01-05"),
        ("d.txt", _dpc9("1e400"), "quantity for INFOSYS LTD"),
        ("d.txt", _dpc9("1e999999"), "can't be read or is out of range"),
        ("d.txt", _dpc9("1e-999999"), "can't be read or is out of range"),
        ("d.txt", _dpc9("1e-61"), "quantity for INFOSYS LTD.*too many decimal places"),
        # These fail in the parser's own arithmetic.
        ("t.csv", _tradebook("1e-1000080"), "can't be read or is out of range"),
        ("t.csv", _tradebook("1e30"), "can't be read or is out of range"),
        ("d.txt", _dpc9("1e1000000"), "can't be read or is out of range"),
    ],
)
def test_a_number_out_of_range_is_refused_with_a_message(
    db, filename: str, raw: bytes, message: str
) -> None:
    with pytest.raises(IngestionError, match=message):
        preview_import(db[1], raw, filename)


def test_a_tax_charge_out_of_range_is_refused(db) -> None:
    sale = SyntheticTxn(
        date="10-Feb-2024",
        description="Redemption",
        amount="(1,000.00)",
        units="(10.000)",
        nav="100.0000",
        balance="90.000",
    )
    stt = SyntheticTxn(date="10-Feb-2024", description="STT Paid", amount="1208160012345678.00")
    with pytest.raises(IngestionError, match="STT for Parag Parikh"):
        preview_import(db[1], _mfcentral(sale, stt, closing="90.000"), "mf.pdf")


@pytest.mark.parametrize(
    ("filename", "raw"),
    [("t.csv", _tradebook("99999999999999", "9.99")), ("d.txt", _dpc9("999999999999999.999"))],
)
def test_the_largest_accepted_numbers_can_be_exported_and_read_back(
    db, filename: str, raw: bytes
) -> None:
    cfg, conn = db
    preview = preview_import(conn, raw, filename)
    pans = {u.account_key: PAN for u in preview.unconfirmed_accounts}
    assert commit_import(conn, cfg, preview, raw, pan_confirmations=pans).inserted_events == 1
    # The export reads its own file back and raises if it can't.
    assert export_ledger_archive(conn)


# 8. A file marked as UTF-8 with a damaged byte -----------------------------------------------

NESTLE = "INE239A01024"
BROKER_HEADING = "Dt,Company,ISIN No,B/S,Qty,Rate,Amt\n"


def _marked_and_damaged(text: str) -> bytes:
    """The text saved with the UTF-8 mark, each "?" swapped for a byte UTF-8 never uses."""
    return text.encode("utf-8-sig").replace(b"?", b"\xff")


@pytest.mark.parametrize(
    "text",
    [
        ZERODHA_HEADER
        + f"INFY,{INFY},2026-01-05,NSE,EQ,buy,1,10,T?1\n"
        + f"NESTLÉ,{NESTLE},2026-01-06,NSE,EQ,buy,1,10,T2\n",
        ROWS.replace("15005,0", "15005,?") + ROWS.removeprefix(CHAV_HEADER),
        BROKER_HEADING.replace("Company", "Comp?ny") + f"05-01-2026,NESTLÉ,{NESTLE},B,1,10,10\n",
        BROKER_HEADING + f"05-01-2026,Rel?ance,{REL},B,1,10,10\n",
    ],
    ids=["zerodha", "chavanni-csv", "unknown-heading", "unknown-row"],
)
def test_a_damaged_utf8_file_is_refused_and_says_which_line(db, text: str) -> None:
    cfg, conn = db
    raw = _marked_and_damaged(text)
    line = 1 + next(i for i, row in enumerate(raw.splitlines()) if b"\xff" in row)

    client = client_for(cfg, conn)
    for url, name in (
        ("/api/imports/preview", "trades.csv"),
        ("/api/imports/preview", "trades.tsv"),
        ("/api/imports/preview", "trades"),
        ("/api/imports/mapping/plan", "trades.csv"),
    ):
        files = {"file": (name, raw, "text/csv")}
        refused = client.post(url, files=files, headers=ORIGIN)
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == (
            f"Line {line} has a damaged character. The file is marked as UTF-8 text, so "
            "Chavanni won't guess at it. Download it again, or correct that line and save it "
            "as UTF-8."
        )


def test_a_windows_1252_file_without_the_mark_can_still_be_matched_by_columns(db) -> None:
    raw = BS_FILE.decode().replace("Reliance", "NESTLÉ").encode("cp1252")
    mapping = dict(analyze_mapping(db[1], raw, "trades.csv")["mapping"])
    mapping.update(kind="shares_etf", account_name="Broker", date_order="dmy")
    rows = preview_import(db[1], raw, "trades.csv", mapping=mapping).diff_events
    assert [r.instrument_name for r in rows] == ["NESTLÉ", "NESTLÉ"]


def test_a_marked_file_damaged_or_cut_short_is_still_recognised_by_its_start() -> None:
    whole = (BROKER_HEADING + "05-01-2026,NESTLÉ\n").encode("utf-8-sig")
    inside_a_letter = len(whole) - 2
    damaged = _marked_and_damaged(BROKER_HEADING + "?\n")
    for raw, size in ((whole, inside_a_letter), (damaged, len(damaged))):
        for decode in (decode_csv_text, decode_head_text):
            assert decode(raw, max_bytes=size).startswith(BROKER_HEADING)
