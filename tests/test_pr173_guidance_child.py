"""The last looks at an unknown file also happen in the limited child process (#168)."""

from __future__ import annotations

import io
import zipfile

import openpyxl
import pytest

from chavanni.core.ingest import file_guidance, limited_child
from chavanni.core.ingest.child_jobs import MAX_CELL_CHARS
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers import mapped_columns
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook
from chavanni.core.ingest.pipeline.preview import detect_and_parse

TRADE_HEADINGS = ["symbol", "isin", "trade_date", "exchange", "segment", "series", "trade_type",
                  "auction", "quantity", "price", "trade_id", "order_id", "order_execution_time"]


def _book(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _with_long_text(raw: bytes, marker: str, chars: int) -> bytes:
    """Replace `marker` in the workbook's text with more characters than openpyxl would write."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(
        out, "w", zipfile.ZIP_DEFLATED
    ) as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name).replace(marker.encode(), b"X" * chars))
    return out.getvalue()


@pytest.mark.parametrize(
    ("raw", "name"), [(b"PK\x03\x04 made up", "a.xlsx"), (b"%PDF-1.4 made up", "a.pdf")]
)
def test_server_process_never_opens_the_file_for_guidance(monkeypatch, raw, name):
    def opened_here(*_args, **_kwargs):
        raise AssertionError("opened in the server process")

    monkeypatch.setattr(file_guidance, "_excel_inspect", opened_here)
    monkeypatch.setattr(file_guidance, "_pdf_inspect", opened_here)
    assert file_guidance.inspect_file(raw, name).kind in ("excel", "pdf")


def test_guidance_still_names_the_columns_of_a_workbook():
    found = file_guidance.inspect_file(_book([["Date", "Qty", "Price"], [1, 2, 3]]), "a.xlsx")
    assert found.kind == "excel"
    assert found.columns == ("Date", "Qty", "Price")
    assert found.header_row_index == 1


def test_a_file_the_child_refuses_still_gets_general_guidance(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise IngestionError("too large")

    monkeypatch.setattr(limited_child, "run_limited_job", refuse)
    info = file_guidance.build_unknown_file_info(b"PK\x03\x04", "a.xlsx")
    assert info.kind == "excel"
    assert info.columns == ()
    assert "Supported formats" in info.message


def test_a_cell_longer_than_excel_allows_is_refused_by_both_readers():
    trade = ["MARKER", "INE001A01036", "2026-04-10", "NSE", "EQ", "EQ", "buy", "false", 10, 100,
             "1", "2", "2026-04-10T10:00:00"]
    raw = _with_long_text(_book([TRADE_HEADINGS, trade]), "MARKER", MAX_CELL_CHARS + 1)
    with pytest.raises(IngestionError, match="32,767"):
        parse_zerodha_tradebook(raw, is_xlsx=True)
    with pytest.raises(IngestionError, match="32,767"):
        mapped_columns.load_table(raw, "a.xlsx")
    allowed = _with_long_text(_book([TRADE_HEADINGS, trade]), "MARKER", MAX_CELL_CHARS)
    assert len(mapped_columns.load_table(allowed, "a.xlsx").rows) == 1


def test_one_long_text_used_in_many_rows_is_refused_by_both_readers():
    trades = [["MARKER", "INE001A01036", "2026-04-10", "NSE", "EQ", "EQ", "buy", "false", 10, 100,
               str(n), "2", "2026-04-10T10:00:00"] for n in range(700)]
    raw = _with_long_text(_book([TRADE_HEADINGS, *trades]), "MARKER", 30_000)
    assert len(raw) < 150_000
    with pytest.raises(IngestionError, match="very long text"):
        parse_zerodha_tradebook(raw, is_xlsx=True)
    with pytest.raises(IngestionError, match="very long text"):
        mapped_columns.load_table(raw, "a.xlsx")
    ordinary = _with_long_text(_book([TRADE_HEADINGS, *trades]), "MARKER", 60)
    assert len(mapped_columns.load_table(ordinary, "a.xlsx").rows) == 700


def test_a_file_name_that_is_not_valid_utf8_still_gets_guidance():
    raw = _book([["Date", "Qty", "Price"], [1, 2, 3]])
    assert file_guidance.inspect_file(raw, "made-up-\udcff.xlsx").columns == ("Date", "Qty", "Price")


@pytest.mark.parametrize("long_at", ["symbol", "name", "account", "institution"])
def test_one_very_long_name_is_refused_in_a_csv_and_a_workbook(long_at):
    long_name = "Q" * 301
    if long_at == "symbol":
        trades = [[long_name if n == 0 else "ABC", "INE001A01036", "2026-04-10", "NSE", "EQ", "EQ",
                   "buy", "false", 10, 100, str(n), "2", "2026-04-10T10:00:00"] for n in range(3)]
        files = [(_book([TRADE_HEADINGS, *trades]), "t.xlsx")]
        files.append((("\n".join(",".join(map(str, r)) for r in [TRADE_HEADINGS, *trades])).encode(), "t.csv"))
    else:
        row = {"trade_date": "2026-04-10", "name": "Made Up Ltd", "kind": "equity", "event_type": "BUY",
               "quantity": "1", "price": "10", "amount": "10", "institution": "Broker", "account": "A1"}
        row[long_at] = long_name
        files = [((",".join(row) + "\n" + ",".join(row.values())).encode(), "c.csv")]
    for raw, name in files:
        with pytest.raises(IngestionError, match="more than 300|max 100 characters"):
            detect_and_parse(raw, name)


@pytest.mark.parametrize("column", ["trade_type", "series", "order_id", "order_execution_time"])
def test_a_very_long_value_in_a_used_tradebook_column_is_refused(column):
    row = dict(zip(TRADE_HEADINGS, ["ABC", "INE001A01036", "2026-04-10", "NSE", "EQ", "EQ", "buy",
                                    "false", "10", "100", "1", "2", "2026-04-10T10:00:00"], strict=True))
    row[column] = "\U000e0001" * 301
    raw = (",".join(row) + "\n" + ",".join(row.values())).encode()
    with pytest.raises(IngestionError, match=f"row 1: {column} has more than 300"):
        detect_and_parse(raw, "tradebook.csv")
