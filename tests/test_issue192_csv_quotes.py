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


# --------------------------------------------------------------------------- #192 review fixes


ZERODHA_HEADING = ",".join(HEAD)


def _zerodha_row(symbol: str, qty: str = "1") -> str:
    return (
        f"{symbol},INE002A01018,2026-04-10,NSE,EQ,EQ,buy,false,{qty},100,{symbol},2,"
        "2026-04-10T10:00:00"
    )


def _zerodha_file(*extra_lines: str, heading: str | None = None) -> bytes:
    lines = [heading or ZERODHA_HEADING]
    lines += [_zerodha_row("DAYA"), _zerodha_row("DAYB"), _zerodha_row("DAYC")]
    lines += list(extra_lines)
    return ("\n".join(lines) + "\n").encode()


Z_FOOTERS = [
    '"Note: prices exclude brokerage, taxes and other charges"',
    'Total,,,,,,"1,23,456.00"',
    '"Total (Rs, incl. charges)","1,23,456.00"',
    '"Disclaimer: statement generated on 12-04-2026,\nno signature needed, test only"',
    '"Made Up Securities Ltd\n12, MG Road, Bengaluru 560001\nPhone 0000000000"',
]


@pytest.mark.parametrize("footer", Z_FOOTERS)
def test_zerodha_footer_rows_with_quoted_commas_or_breaks_are_read(footer: str) -> None:
    parsed = parse_zerodha_tradebook(
        _zerodha_file("", footer), is_xlsx=False, filename="t.csv"
    )
    assert len(parsed.events) == 3


GENERIC_HEADING = "Date,ISIN,Stock Name,Buy/Sell,Quantity,Price,Amount,Remarks"
GENERIC_FIELDS = ["date", "isin", "name", "type", "quantity", "price", "amount", "ignore"]


def _generic_file(*extra_lines: str, heading: str | None = None) -> bytes:
    lines = [
        heading or GENERIC_HEADING,
        "2026-04-01,INE002A01018,Aaa,buy,1,100,100,ok",
        "2026-04-02,INE002A01018,Bbb,buy,2,100,200,ok",
        "2026-04-03,INE002A01018,Ccc,sell,3,100,300,ok",
    ]
    lines += list(extra_lines)
    return ("\n".join(lines) + "\n").encode()


GENERIC_FOOTERS = [
    '"Note: prices exclude brokerage, taxes and other charges"',
    'Total,,,,,,"1,23,456.00"',
    '"Total (Rs, incl. charges)","1,23,456.00"',
    '"Disclaimer: statement generated on 12-04-2026,\nno signature needed, test only"',
    '"Made Up Securities Ltd\n12, MG Road, Bengaluru 560001\nPhone 0000000000"',
    '"* Rates are inclusive of GST, STT, stamp duty"',
    '"Grand Total, all trades",,,,,,"20,056.75"',
    '"Notes:\n1. INE002A01018, bonus pending\n2. contact support"',
]


@pytest.mark.parametrize("footer", GENERIC_FOOTERS)
def test_generic_footer_rows_with_quoted_commas_or_breaks_are_read(footer: str) -> None:
    raw = _generic_file("", footer)
    table = mapped_columns.load_table(raw, "g.csv")
    assert len(table.rows) >= 4
    plan = analyze_mapping(
        None,
        raw,
        "g.csv",
        mapping={
            "fields": GENERIC_FIELDS,
            "columns": GENERIC_HEADING.split(","),
            "kind": "shares_etf",
            "account_name": "Made Up",
        },
    )
    assert plan["errors"] == []
    assert plan["can_preview"]


def test_multiline_and_escaped_quote_headings_are_read_and_normalised() -> None:
    z_heading = ZERODHA_HEADING.replace("trade_date", '"trade\ndate"')
    parsed = parse_zerodha_tradebook(
        _zerodha_file(heading=z_heading), is_xlsx=False, filename="t.csv"
    )
    assert len(parsed.events) == 3

    raw = _generic_file(
        heading='"Trade\nDate",ISIN,Stock Name,Buy/Sell,Quantity,Price,Amount,Remarks'
    )
    table = mapped_columns.load_table(raw, "g.csv")
    assert table.columns[0] == "Trade Date"
    plan = analyze_mapping(
        None,
        raw,
        "g.csv",
        mapping={
            "fields": GENERIC_FIELDS,
            "columns": table.columns,
            "kind": "shares_etf",
            "account_name": "Made Up",
        },
    )
    assert plan["errors"] == []
    assert plan["can_preview"]

    quoted_heading = (
        'Date,ISIN,Stock Name,Buy/Sell,Quantity,"Price ""avg""",Amount,Remarks'
    )
    table = mapped_columns.load_table(_generic_file(heading=quoted_heading), "g.csv")
    assert table.columns[5] == 'Price "avg"'


CH_HEAD = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees"


def _chavanni_row(**overrides: str) -> str:
    values = {
        "account": "Broker",
        "pan": "ABCDE1234F",
        "kind": "equity",
        "isin": "INE002A01018",
        "ticker": "DAYA",
        "name": "Aaa Ltd",
        "event_type": "BUY",
        "trade_date": "2024-04-01",
        "quantity": "10",
        "price": "100",
        "amount": "1000",
        "fees": "0",
    }
    values.update(overrides)
    return ",".join(values[k] for k in values)


@pytest.mark.parametrize(
    "overrides",
    [
        {"account": 'Bro"ker'},
        {"pan": 'ABCDE"1234F'},
        {"kind": 'equ"ity'},
        {"isin": 'INE00"2A01018'},
        {"ticker": 'DAY"A'},
        {"event_type": 'BU"Y'},
        {"trade_date": '2024-04-0"1'},
        {"quantity": '1"0'},
        {"price": '10"0'},
        {"amount": '100"0'},
        {"fees": '0"0'},
    ],
)
def test_chavanni_literal_quote_is_refused_in_used_data_columns(overrides: dict[str, str]) -> None:
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv

    text = CH_HEAD + "\n" + _chavanni_row(**overrides) + "\n"
    with pytest.raises(IngestionError, match=r"line 2.*stray quotation") as exc:
        parse_chavanni_csv(text.encode())
    assert "Excel or LibreOffice" in str(exc.value)


def test_chavanni_literal_quote_in_name_or_ignored_notes_is_read() -> None:
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv

    text = (
        CH_HEAD
        + ",notes\n"
        + _chavanni_row(name='Aaa "Ltd')
        + ',5" pipe\n'
    )
    parsed = parse_chavanni_csv(text.encode())
    assert len(parsed.events) == 1
    assert parsed.instruments["INE002A01018"].name == 'Aaa "Ltd'


@pytest.mark.parametrize(
    ("idx", "bad"),
    [
        (0, 'DA"YA'),
        (1, 'INE00"2A01018'),
        (2, '2026-04-0"2'),
        (3, 'N"S'),
        (4, 'E"Q'),
        (5, 'S"1'),
        (6, 'bu"y'),
        (8, '15"0'),
        (9, '10"0'),
        (10, '1"1'),
        (11, '2"2'),
        (12, '2026-04-10T10:00:0"0'),
    ],
)
def test_zerodha_literal_quote_is_refused_in_used_columns(idx: int, bad: str) -> None:
    row = [
        "DAYA", "INE002A01018", "2026-04-10", "NSE", "EQ", "EQ", "buy", "false",
        "1", "100", "1", "2", "2026-04-10T10:00:00",
    ]
    row[idx] = bad
    text = ZERODHA_HEADING + "\n" + ",".join(row) + "\n"
    with pytest.raises(IngestionError, match=r"line 2.*stray quotation"):
        parse_zerodha_tradebook(text.encode(), is_xlsx=False, filename="a.csv")


def test_zerodha_literal_quote_in_remarks_is_read() -> None:
    head = ZERODHA_HEADING + ",Remarks"
    row = _zerodha_row("DAYA") + ',5" pipe'
    parsed = parse_zerodha_tradebook(
        (head + "\n" + row + "\n").encode(), is_xlsx=False, filename="a.csv"
    )
    assert len(parsed.events) == 1


@pytest.mark.parametrize(
    ("heading", "bad"),
    [
        ("ISIN", 'INE00"2A01018'),
        ("Date", '2026-04-0"1'),
        ("Quantity", '1"0'),
        ("Price", '10"0'),
        ("Buy/Sell", 'bu"y'),
        ("Ticker", 'DAY"A'),
        ("PAN", 'ABCDE"1234F'),
        ("Segment", 'E"Q'),
        ("Trade ID", '1"1'),
    ],
)
def test_mapped_literal_quote_is_refused_in_used_or_code_columns(heading: str, bad: str) -> None:
    heads = ["Date", "ISIN", "Stock Name", "Buy/Sell", "Quantity", "Price", "Ticker", "PAN", "Segment", "Trade ID"]
    row = ["2026-04-01", "INE002A01018", "Aaa", "buy", "1", "100", "DAYA", "ABCDE1234F", "EQ", "1"]
    if heading == "Stock Name":
        pass
    row[heads.index(heading)] = bad
    text = ",".join(heads) + "\n" + ",".join(row) + "\n"
    with pytest.raises(IngestionError, match=r"line 2.*stray quotation"):
        mapped_columns.load_table(text.encode(), "g.csv")


def test_mapped_literal_quote_in_name_or_remarks_is_read() -> None:
    text = (
        "Date,ISIN,Stock Name,Buy/Sell,Quantity,Price,Remarks\n"
        '2026-04-01,INE002A01018,Aa"a Ltd,buy,1,100,5" pipe\n'
    )
    table = mapped_columns.load_table(text.encode(), "g.csv")
    assert table.rows[0].cells[2] == 'Aa"a Ltd'
    assert table.rows[0].cells[6] == '5" pipe'
    plan = analyze_mapping(
        None,
        text.encode(),
        "g.csv",
        mapping={
            "fields": ["date", "isin", "name", "type", "quantity", "price", "ignore"],
            "columns": table.columns,
            "kind": "shares_etf",
            "account_name": "Made Up",
        },
    )
    assert plan["errors"] == []
    assert plan["can_preview"]


def test_mapped_literal_quote_in_detected_status_column_is_refused() -> None:
    text = (
        "Date,ISIN,Stock Name,Buy/Sell,Quantity,Price,Remarks\n"
        "2026-04-01,INE002A01018,Aaa,buy,1,100,Rejected\n"
        '2026-04-02,INE002A01018,Aaa,buy,2,100,Re"jected\n'
    )
    with pytest.raises(IngestionError, match=r"line 3.*stray quotation"):
        analyze_mapping(
            None,
            text.encode(),
            "g.csv",
            mapping={
                "fields": ["date", "isin", "name", "type", "quantity", "price", "ignore"],
                "columns": text.splitlines()[0].split(","),
                "kind": "shares_etf",
                "account_name": "Made Up",
            },
        )


def test_saved_use_answer_for_closed_word_is_asked_again(tmp_path) -> None:
    from chavanni.core.ingest.parsers.mapped import analyze_mapping as plan_file
    from test_issue40_column_mapping import add_instrument, commit_mapped, setup, unique_mapping

    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin="INE002A01018", ticker="MADEUP", name="Made Up Ltd")
    raw1 = (
        b"Date,Ticker,Type,Qty,Price,Remarks\n"
        b"2026-04-01,MADEUP,Buy,1,100,\n"
        b"2026-04-02,MADEUP,Buy,2,100,Rejected\n"
    )
    plan1 = plan_file(conn, raw1, "one.csv")
    mapping1 = unique_mapping(plan1, kind="shares_etf", account_name="Made Up Broker")
    mapping1["instruments"] = dict(plan1["mapping"].get("instruments") or {})
    mapping1["status_words"] = {"Remarks": {"rejected": "use"}}
    commit_mapped(conn, cfg, raw1, "one.csv", mapping1)

    raw2 = (
        b"Date,Ticker,Type,Qty,Price,Remarks\n"
        b"2026-04-03,MADEUP,Buy,3,100,Rejected\n"
    )
    plan2 = plan_file(conn, raw2, "two.csv")
    assert plan2["saved_mapping"] is not None
    status = plan2["questions"]["status_columns"]
    assert status and status[0]["column"] == "Remarks"
    words = {w["word"]: w for w in status[0]["words"]}
    assert words["Rejected"]["value"] is None
    assert any("Rejected" in m for m in plan2["missing"])
    assert not plan2["can_preview"]
    conn.close()


WRAPPED_HEADINGS = [
    "Net\nAmount", "Transaction\nType", "Total\nCharges", "Brokerage\n(Rs)", "STT\n(Rs)",
    "Amount\n(Rs.)", "Price\n(INR)", "Company\nName", "Buy/Sell\nIndicator", "Remarks\n(optional)",
    "Contract\nNote No.", "Charges\n(STT, GST, stamp duty)", "Value as on\n31-03-2025",
    "Brokerage\n0.03%",
]


@pytest.mark.parametrize("wrapped", WRAPPED_HEADINGS)
def test_any_wrapped_heading_is_read(wrapped: str) -> None:
    heading = ",".join([*GENERIC_HEADING.split(",")[:-1], f'"{wrapped}"'])
    table = mapped_columns.load_table(_generic_file(heading=heading), "g.csv")
    assert table.columns[-1] == wrapped.replace("\n", " ")
    assert len(table.rows) == 3

    rows = [_zerodha_row(symbol) + ",x" for symbol in ("DAYA", "DAYB")]
    text = "\n".join([f'{ZERODHA_HEADING},"{wrapped}"', *rows]) + "\n"
    parsed = parse_zerodha_tradebook(text.encode(), is_xlsx=False, filename="t.csv")
    assert len(parsed.events) == 2


@pytest.mark.parametrize(
    "swallowed", ["2026-04-02,INE002A01018,Bbb,buy,2", "Broker,ABCDE1234F", "Bbb,1,200"]
)
def test_heading_that_swallowed_a_row_is_refused(swallowed: str) -> None:
    heading = ",".join([*GENERIC_HEADING.split(",")[:-1], f'"Remarks\n{swallowed}"'])
    with pytest.raises(IngestionError, match="more rows of this table"):
        mapped_columns.load_table(_generic_file(heading=heading), "g.csv")


def test_heading_that_swallowed_the_first_cell_of_a_row_is_refused() -> None:
    raw = b'Date,Name,"Type\n2026-04-01",Aaa,buy,1,100\n2026-04-02,Bbb,buy,2,100\n'
    with pytest.raises(IngestionError, match="line 2: a quoted cell spans lines"):
        mapped_columns.load_table(raw, "g.csv")


def test_chavanni_quote_in_a_name_that_identifies_the_holding_is_refused() -> None:
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv

    good = _chavanni_row(isin="", ticker="", name="Unlisted Ccc Pvt Ltd")
    bad = _chavanni_row(isin="", ticker="", name='Unlisted Ccc" Pvt Ltd', event_type="SELL")
    with pytest.raises(IngestionError, match=r"line 3: a stray quotation mark.*'name'"):
        parse_chavanni_csv(f"{CH_HEAD}\n{good}\n{bad}\n".encode())


@pytest.mark.parametrize(
    "line",
    ['Client ID,AB123"4', 'Client ID,AB"1234', 'Client ID,A"B1234', 'Client" ID,AB1234', 'Client ID: AB12"34',
     'Client ID,A"1234', 'Clie"t ID,AB1234', 'Client"ID,AB1234', 'Tradebook "or AB1234'],
)
def test_zerodha_quote_in_the_client_id_line_is_refused(line: str) -> None:
    raw = (line + "\nTradebook for made-up data\n\n").encode() + _zerodha_file()
    with pytest.raises(IngestionError, match="line 1: a stray quotation mark above the table"):
        parse_zerodha_tradebook(raw, is_xlsx=False, filename="tradebook-AB1234-EQ.csv")


def _facts(parsed) -> list[tuple[str, ...]]:
    return sorted(
        tuple(str(v) for v in (
            ev.account_key, ev.instrument_key, ev.event_type, ev.trade_date, ev.quantity, ev.price, ev.amount
        ))
        for ev in parsed.events
    )


def _quote_bases() -> list[tuple[str, str]]:
    ccc = {"isin": "", "ticker": "", "name": "Unlisted Ccc Pvt Ltd"}
    return [
        (
            "chavanni",
            "\n".join([
                CH_HEAD + ",notes",
                _chavanni_row() + ",a note",
                _chavanni_row(**ccc) + ',"two, parts"',
                _chavanni_row(**ccc, event_type="SELL", trade_date="2025-01-15", quantity="4", amount="400") + ",",
            ]) + "\n",
        ),
        (
            "zerodha",
            "Client ID,AB1234\nTradebook for made-up data\n\n"
            + _zerodha_file("", Z_FOOTERS[2], heading=ZERODHA_HEADING.replace("trade_type", '"trade\ntype"')).decode(),
        ),
    ]


@pytest.mark.parametrize(("kind", "text"), _quote_bases())
def test_one_quote_added_or_removed_never_changes_a_trade_silently(kind: str, text: str) -> None:
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv

    def read(raw: str):
        if kind == "chavanni":
            return parse_chavanni_csv(raw.encode())
        return parse_zerodha_tradebook(raw.encode(), is_xlsx=False, filename="t.csv")

    want = _facts(read(text))
    variants = [text[:i] + '"' + text[i:] for i in range(len(text) + 1)]
    variants += [text[:i] + text[i + 1:] for i, char in enumerate(text) if char == '"']
    # A quote in place of a character above the table.
    table_at = text.index(CH_HEAD if kind == "chavanni" else "symbol")
    variants += [text[:i] + '"' + text[i + 1:] for i in range(table_at)]
    for variant in variants:
        try:
            parsed = read(variant)
        except IngestionError:
            continue
        assert _facts(parsed) == want or parsed.warnings, variant
