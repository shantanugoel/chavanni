"""Issue #192: damaged quotation marks refused, real Excel quotes accepted, mixed remarks asked."""

from __future__ import annotations

import pytest

from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers import mapped_columns
from chavanni.core.ingest.parsers.csv_guard import read_csv_strict
from chavanni.core.ingest.parsers.mapped import analyze_mapping, parse_mapped
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook

HEAD = [
    "symbol", "isin", "trade_date", "exchange", "segment", "series", "trade_type",
    "auction", "quantity", "price", "trade_id", "order_id", "order_execution_time",
]

MAPPED_HEADING = "Date,ISIN,Name,Type,Quantity,Price,Remarks"
MAPPED_FIELDS = ["date", "isin", "name", "type", "quantity", "price", "ignore"]


def _mapped_plan(text: str, fields: list[str] | None = None, **extra):
    mapping = {
        "fields": list(fields or MAPPED_FIELDS),
        "columns": text.splitlines()[0].split(","),
        "kind": "shares_etf",
        "account_name": "Made Up",
        **extra,
    }
    return analyze_mapping(None, text.encode(), "a.csv", mapping=mapping)


def test_two_matching_quote_mistakes_mapped_refuse() -> None:
    text = (
        f"{MAPPED_HEADING}\n"
        "2026-04-01,INE100A01018,Aaa,buy,1,100,ok\n"
        '2026-04-02,INE101A01018,"Bbb,buy,2,100,ok\n'
        '2026-04-03,INE102A01018,Ccc",buy,3,100,ok\n'
        "2026-04-04,INE103A01018,Ddd,buy,4,100,ok\n"
    )
    with pytest.raises(IngestionError, match=r"line \d+") as exc:
        mapped_columns.load_table(text.encode(), "a.csv")
    assert "Excel or LibreOffice" in str(exc.value)
    with pytest.raises(IngestionError, match=r"line \d+"):
        _mapped_plan(text)


def test_swallowed_heading_quote_refuses() -> None:
    text = (
        'Date,ISIN,Name,Type,Quantity,Price,"Remarks\n'
        "2026-04-01,INE100A01018,Aaa,buy,1,100,ok\n"
        "2026-04-02,INE100A01018,Bbb,buy,2,100,ok\n"
        '2026-04-03,INE100A01018,Ccc, Ltd",buy,3,100,ok\n'
        "2026-04-04,INE100A01018,Ddd,buy,4,100,ok\n"
    )
    with pytest.raises(IngestionError, match=r"line \d+") as exc:
        mapped_columns.load_table(text.encode(), "a.csv")
    assert "Excel or LibreOffice" in str(exc.value)


def test_excel_text_cells_are_read_as_their_value() -> None:
    records = read_csv_strict('a,="1001",b\n', ",", "CSV")
    assert records[0].cells == ["a", "1001", "b"]
    records = read_csv_strict('a,"=""1001""",b\n', ",", "CSV")
    assert records[0].cells == ["a", "1001", "b"]

    row = [
        "DAYA", "INE002A01018", "2026-04-10", "NSE", "EQ", "EQ", "buy", "false",
        "1", "100", '="1001"', "2", "2026-04-10T10:00:00",
    ]
    text = ",".join(HEAD) + "\n" + ",".join(row) + "\n"
    parsed = parse_zerodha_tradebook(text.encode(), is_xlsx=False, filename="a.csv")
    assert len(parsed.events) == 1
    assert parsed.events[0].detail["trade_id"] == "1001"


def test_unquoted_quote_in_remark_and_space_after_closing_quote_are_read() -> None:
    text = (
        f"{MAPPED_HEADING}\n"
        '2026-04-01,INE100A01018,"Aaa, Ltd" ,buy,1,100,5" pipe\n'
        "2026-04-02,INE100A01018,Bbb,buy,2,100,ok\n"
    )
    table = mapped_columns.load_table(text.encode(), "a.csv")
    assert [row.cells[2] for row in table.rows] == ["Aaa, Ltd", "Bbb"]
    assert table.rows[0].cells[6] == '5" pipe'
    plan = _mapped_plan(text)
    assert plan["errors"] == []
    assert plan["can_preview"]


def test_quote_refusals_say_what_to_do_and_which_line() -> None:
    cases = [
        'Date,Name\n2026-04-01,Aaa\n2026-04-02,"Bbb\n2026-04-03,Ccc\n',
        'Date,Name\n2026-04-01,Aaa"\n',
        'Date,Name\n2026-04-01,"Aaa"x\n',
    ]
    for text in cases:
        with pytest.raises(IngestionError) as exc:
            mapped_columns.load_table(text.encode(), "a.csv")
        message = str(exc.value)
        assert "line " in message
        assert "Excel or LibreOffice" in message
        assert "CSV or XLSX" in message


def test_mixed_remarks_column_asks_for_meanings_and_keeps_closed_rows_out() -> None:
    text = (
        f"{MAPPED_HEADING}\n"
        "2026-04-01,INE002A01018,Aaa,buy,1,100,\n"
        "2026-04-02,INE002A01018,Aaa,buy,2,100,SIP\n"
        "2026-04-03,INE002A01018,Aaa,buy,3,100,done\n"
        "2026-04-04,INE002A01018,Aaa,buy,4,100,Rejected\n"
    )
    plan = _mapped_plan(text)
    assert plan["errors"] == []
    assert not plan["can_preview"]
    status = plan["questions"]["status_columns"]
    assert len(status) == 1
    assert status[0]["column"] == "Remarks"
    words = {w["word"]: w for w in status[0]["words"]}
    assert set(words) == {"SIP", "done", "Rejected"}
    assert words["Rejected"]["value"] == "leave_out"
    assert words["SIP"]["value"] is None
    assert any("SIP" in m for m in plan["missing"])

    mapping = dict(plan["mapping"])
    mapping["fields"] = list(plan["mapping"]["fields"])
    mapping["status_words"] = {
        "Remarks": {"sip": "leave_out", "done": "use", "rejected": "leave_out"}
    }
    statement = parse_mapped(None, text.encode(), "a.csv", mapping)
    assert sorted(e.trade_date.isoformat() for e in statement.events) == [
        "2026-04-01",
        "2026-04-03",
    ]
    assert any("SIP" in w for w in statement.warnings)
    assert any("Rejected" in w for w in statement.warnings)


def test_mixed_closed_word_in_a_cell_names_that_cell() -> None:
    text = (
        "Date,Name,Type,Quantity,Price,Remarks\n"
        "2026-04-01,Made Up Ltd,buy,1,100,ok\n"
        "2026-04-02,Made Up Ltd,buy,2,100,Rejected because price\n"
    )
    plan = _mapped_plan(
        text,
        fields=["date", "name", "type", "quantity", "price", "ignore"],
    )
    assert plan["errors"]
    message = " ".join(plan["errors"])
    assert "line 3" in message
    assert "Remarks" in message
    assert "Rejected because price" in message
    assert not plan["can_preview"]

    head = ",".join(HEAD + ["Remarks"])
    row = [
        "DAYA", "INE002A01018", "2026-04-10", "NSE", "EQ", "EQ", "buy", "false",
        "1", "100", "1", "2", "2026-04-10T10:00:00", "Rejected because price",
    ]
    with pytest.raises(IngestionError, match="Match the columns yourself") as exc:
        parse_zerodha_tradebook(
            (head + "\n" + ",".join(row) + "\n").encode(),
            is_xlsx=False,
            filename="a.csv",
        )
    assert "line 2" in str(exc.value)
    assert "Rejected because price" in str(exc.value)
