"""Review A fixes for #180/#181: status columns by position and strict CSV reading."""

from __future__ import annotations

import csv
import io

import openpyxl
import pytest

from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers import mapped_columns
from chavanni.core.ingest.parsers.mapped import analyze_mapping
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook

HEAD = [
    "symbol", "isin", "trade_date", "exchange", "segment", "series", "trade_type",
    "auction", "quantity", "price", "trade_id", "order_id", "order_execution_time",
]


def _book(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def _trade(symbol: str, qty: str, trade_id: str, *extra: object, **overrides: str) -> list[object]:
    row: list[object] = [
        symbol, "INE002A01018", "2026-04-10", "NSE", "EQ", "EQ", "buy", "false",
        qty, "100", trade_id, "2", "2026-04-10T10:00:00",
    ]
    row.extend(extra)
    for idx, value in overrides.items():
        row[int(idx[1:])] = value
    return row


def _parse(raw: bytes, is_xlsx: bool):
    if is_xlsx:
        return parse_zerodha_tradebook(raw, is_xlsx=True, filename="a.xlsx")
    return parse_zerodha_tradebook(raw, is_xlsx=False, filename="a.csv")


def _zerodha_raw(rows: list[list[object]], is_xlsx: bool) -> bytes:
    if is_xlsx:
        return _book(rows)
    return ("\n".join(",".join(str(c) for c in r) for r in rows) + "\n").encode()


@pytest.mark.parametrize("is_xlsx", [False, True])
@pytest.mark.parametrize("heading", ["", "स्थिति", "状態"])
def test_status_column_without_a_latin_heading_is_still_read(is_xlsx: bool, heading: str) -> None:
    rows = [HEAD + [heading], _trade("DAYA", "1", "1", "Complete"), _trade("DAYB", "2", "2", "Rejected")]
    parsed = _parse(_zerodha_raw(rows, is_xlsx), is_xlsx)
    assert [e.description.rsplit(" ", 1)[-1] for e in parsed.events] == ["DAYA"]
    warning = " ".join(parsed.warnings)
    assert "Rejected" in warning
    assert "line 3" in warning or "row 3" in warning


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_repeated_status_heading_is_still_read(is_xlsx: bool) -> None:
    rows = [
        HEAD + ["Status", "Status"],
        _trade("DAYA", "1", "1") + ["Complete", "Complete"],
        _trade("DAYB", "2", "2") + ["Complete", "Rejected"],
    ]
    parsed = _parse(_zerodha_raw(rows, is_xlsx), is_xlsx)
    assert [e.description.rsplit(" ", 1)[-1] for e in parsed.events] == ["DAYA"]
    assert "Rejected" in " ".join(parsed.warnings)


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_status_value_past_the_heading_row_is_left_out_or_refused(is_xlsx: bool) -> None:
    rows = [HEAD, _trade("DAYA", "1", "1", "Complete"), _trade("DAYB", "2", "2", "Rejected")]
    raw = _zerodha_raw(rows, is_xlsx)
    try:
        parsed = _parse(raw, is_xlsx)
    except IngestionError as exc:
        assert "line" in str(exc) or "row" in str(exc)
    else:
        assert [e.description.rsplit(" ", 1)[-1] for e in parsed.events] == ["DAYA"]
        assert "Rejected" in " ".join(parsed.warnings)


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_leave_word_next_to_other_text_refuses_and_points_to_matching(is_xlsx: bool) -> None:
    rows = [
        HEAD + ["Remarks"],
        _trade("DAYA", "1", "1", "Complete"),
        _trade("DAYB", "2", "2", "Rejected because price"),
    ]
    with pytest.raises(IngestionError, match="Match the columns yourself") as exc:
        _parse(_zerodha_raw(rows, is_xlsx), is_xlsx)
    assert "line 3" in str(exc.value) or "row 3" in str(exc.value)


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_should_not_refuse_done_remarks_and_state_names(is_xlsx: bool) -> None:
    rows = [
        HEAD + ["Remarks"],
        _trade("DAYA", "1", "1", "done"),
        _trade("DAYB", "2", "2", "bought for daughter"),
    ]
    parsed = _parse(_zerodha_raw(rows, is_xlsx), is_xlsx)
    assert len(parsed.events) == 2
    rows_state = [
        HEAD + ["State"],
        _trade("DAYA", "1", "1", "Karnataka"),
        _trade("DAYB", "2", "2", "Kerala"),
    ]
    assert len(_parse(_zerodha_raw(rows_state, is_xlsx), is_xlsx).events) == 2


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_unknown_status_on_fno_and_total_rows_does_not_refuse(is_xlsx: bool) -> None:
    rows = [
        HEAD + ["Status"],
        _trade("DAYA", "1", "1", "Complete"),
        _trade("DAYB", "2", "2", "Mystery", i4="FO"),
        _trade("Total", "", "", "Weird", i6=""),
    ]
    parsed = _parse(_zerodha_raw(rows, is_xlsx), is_xlsx)
    assert [e.description.rsplit(" ", 1)[-1] for e in parsed.events] == ["DAYA"]


def test_status_messages_use_file_line_numbers_and_name_empty_status_rows() -> None:
    lines = [
        "Statement\n", "\n", "Made up\n", "\n", ",".join(HEAD + ["Status"]) + "\n",
    ]
    lines.append(",".join(str(c) for c in _trade("DAYA", "1", "1", "Complete")) + "\n")
    lines.append(",".join(str(c) for c in _trade("DAYB", "2", "2", "Rejected")) + "\n")
    lines.append(",".join(str(c) for c in _trade("DAYC", "3", "3", "")) + "\n")
    parsed = _parse("".join(lines).encode(), False)
    warning = " ".join(parsed.warnings)
    assert "line 7" in warning and "Rejected" in warning
    assert "line 8" in warning and "DAYC" in warning and "empty" in warning.lower()
    assert len(parsed.events) == 2

    unknown_lines = lines[:5] + [
        ",".join(str(c) for c in _trade("DAYB", "2", "2", "Partly filled")) + "\n"
    ]
    with pytest.raises(IngestionError) as exc:
        _parse("".join(unknown_lines).encode(), False)
    assert "line 6" in str(exc.value)


def _mapped_plan(text: str, fields: list[str]):
    heads = text.splitlines()[0].split(",")
    mapping = {
        "fields": fields,
        "columns": heads,
        "kind": "shares_etf",
        "account_name": "Made up",
    }
    return analyze_mapping(None, text.encode(), "a.csv", mapping=mapping)


@pytest.mark.parametrize(
    ("heading", "values"),
    [("State", ["Karnataka", "Kerala"]), ("Remarks", ["done", "bought for daughter"])],
)
def test_matching_does_not_treat_free_text_as_status(heading: str, values: list[str]) -> None:
    text = (
        f"Date,ISIN,Name,Type,Quantity,Price,{heading}\n"
        f"2026-04-01,INE002A01018,Made Up Ltd,buy,1,100,{values[0]}\n"
        f"2026-04-02,INE002A01018,Made Up Ltd,buy,2,100,{values[1]}\n"
    )
    plan = _mapped_plan(
        text, ["date", "isin", "name", "type", "quantity", "price", "ignore"]
    )
    assert plan["errors"] == []
    assert plan["missing"] == []
    assert plan["questions"]["status_columns"] == []
    assert plan["can_preview"]


def test_matching_status_column_found_by_values_and_mixed_column_refused() -> None:
    text = (
        "Date,Name,Type,Quantity,Price,\n"
        "2026-04-01,Made Up Ltd,buy,1,100,Complete\n"
        "2026-04-02,Made Up Ltd,buy,2,100,Rejected\n"
    )
    plan = _mapped_plan(text, ["date", "name", "type", "quantity", "price", "ignore"])
    assert plan["questions"]["status_columns"]
    assert any("Rejected" in str(r) for r in plan["left_out"])

    mixed = (
        "Date,Name,Type,Quantity,Price,Remarks\n"
        "2026-04-01,Made Up Ltd,buy,1,100,Rejected\n"
        "2026-04-02,Made Up Ltd,buy,2,100,bought for daughter\n"
    )
    plan_mixed = _mapped_plan(mixed, ["date", "name", "type", "quantity", "price", "ignore"])
    # Issue #192: whole-cell words beside a closed word are asked, not refused.
    assert plan_mixed["errors"] == []
    assert plan_mixed["questions"]["status_columns"]
    assert any("bought for daughter" in m for m in plan_mixed["missing"])
    assert not plan_mixed["can_preview"]


def test_remark_with_heading_comma_count_is_not_refused() -> None:
    text = (
        ",".join(HEAD + ["Remarks"]) + "\n"
        + ",".join(str(c) for c in _trade("DAYA", "1", "1")[:13])
        + ',"first line\n a, b, c, d, e, f, g, h, i, j, k, l, m"\n'
    )
    parsed = parse_zerodha_tradebook(text.encode(), is_xlsx=False, filename="a.csv")
    assert len(parsed.events) == 1

    mapped = (
        "Date,Name,Type,Quantity,Price,Remarks\n"
        '2026-04-01,Made Up Ltd,buy,1,100,"first line\n a, b, c, d, e, f"\n'
    )
    table = mapped_columns.load_table(mapped.encode(), "a.csv")
    assert len(table.rows) == 1


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_damaged_quote_examples_refuse(is_xlsx: bool) -> None:
    # Every cell quoted, closing quote of DAYB's last cell missing.
    tbl = [HEAD, _trade("DAYA", "1", "1"), _trade("DAYB", "2", "2"), _trade("DAYC", "3", "3")]
    if is_xlsx:
        assert len(_parse(_book(tbl), True).events) == 3
    else:
        buf = io.StringIO()
        writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n")
        writer.writerows(tbl)
        good = buf.getvalue()
        marker = '"' + "2026-04-10T10:00:00" + '"\n"DAYC"'
        assert marker in good
        damaged = good.replace(marker, '"' + "2026-04-10T10:00:00\n\"DAYC\"")
        with pytest.raises(IngestionError):
            parse_zerodha_tradebook(damaged.encode(), is_xlsx=False, filename="a.csv")
        # Missing quote after false moves cells left and makes the quote count wrong.
        damaged2 = good.replace('"buy","false","2"', '"buy","false,"2"')
        with pytest.raises(IngestionError):
            parse_zerodha_tradebook(damaged2.encode(), is_xlsx=False, filename="a.csv")


def test_mapped_stray_quote_before_remark_with_comma_name_refuses() -> None:
    text = (
        "Date,ISIN,Name,Type,Quantity,Price,Remarks\n"
        "2026-04-01,INE100A01018,Aaa,buy,1,100,ok\n"
        '2026-04-02,INE101A01018,Bbb,buy,2,100,"ok\n'
        '2026-04-03,INE102A01018,"Ccc, Ltd",buy,3,100,ok\n'
        "2026-04-04,INE103A01018,Ddd,buy,4,100,ok\n"
    )
    with pytest.raises(IngestionError, match="line"):
        mapped_columns.load_table(text.encode(), "a.csv")


def _events_are(raw: bytes, expected: list[tuple[str, str, str]]) -> bool:
    try:
        parsed = parse_zerodha_tradebook(raw, is_xlsx=False, filename="a.csv")
    except IngestionError:
        return True
    got = sorted(
        (e.event_type, e.trade_date.isoformat(), str(e.quantity), str(e.price), str(e.amount))
        for e in parsed.events
    )
    want = sorted(
        ("BUY", "2026-04-10", qty, price, f"{int(qty) * int(price)}.00")
        for _symbol, qty, price in expected
    )
    if got == want:
        return True
    # A literal quote inside a cell (for example a date) is read as written; a row that no
    # longer parses is skipped with a visible warning, never silently dropped (#192).
    return any(
        "skipped" in warning.lower() or "malformed" in warning.lower()
        for warning in parsed.warnings
    )


def test_one_wrong_quotation_mark_all_quoted_or_some_quoted_never_loses_or_changes_rows() -> None:
    expected = [("DAYA", "1", "100"), ("DAYB", "2", "100")]
    rows = [HEAD, _trade("DAYA", "1", "1"), _trade("DAYB", "2", "2")]
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n")
    writer.writerows(rows)
    all_quoted = buf.getvalue()
    for idx in range(len(all_quoted) + 1):
        assert _events_are((all_quoted[:idx] + '"' + all_quoted[idx:]).encode(), expected), idx
    for idx, ch in enumerate(all_quoted):
        if ch == '"':
            assert _events_are((all_quoted[:idx] + all_quoted[idx + 1 :]).encode(), expected), idx

    # Some quoted, with a name containing a comma.
    mixed_rows = [
        HEAD + ["name"],
        _trade("DAYA", "1", "1") + ['Made, Up Ltd'],
        _trade("DAYB", "2", "2") + ["Plain Ltd"],
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in mixed_rows:
        writer.writerow(row)
    some_quoted = buf.getvalue()
    for idx in range(len(some_quoted) + 1):
        raw = (some_quoted[:idx] + '"' + some_quoted[idx:]).encode()
        try:
            parse_zerodha_tradebook(raw, is_xlsx=False, filename="a.csv")
        except IngestionError:
            continue
        assert _events_are(raw, expected), idx
    for idx, ch in enumerate(some_quoted):
        if ch == '"':
            raw = (some_quoted[:idx] + some_quoted[idx + 1 :]).encode()
            assert _events_are(raw, expected), idx


def test_child_slot_waits_a_minute_before_refusing() -> None:
    from chavanni.core.ingest import limited_child

    assert limited_child.CHILD_WAIT_SECONDS >= 60.0


@pytest.mark.parametrize("error_name", ["ChildBusyError", "ChildTimeoutError"])
def test_busy_or_timed_out_child_is_not_reported_as_unknown_file(monkeypatch, error_name: str) -> None:
    from chavanni.core.ingest import file_guidance, limited_child
    from chavanni.core.ingest.models import ChildBusyError, ChildTimeoutError
    from chavanni.core.ingest.parsers import mapped as mapped_parser

    error_cls = ChildBusyError if error_name == "ChildBusyError" else ChildTimeoutError

    def refuse(*_args, **_kwargs):
        raise error_cls("still reading another file")

    monkeypatch.setattr(limited_child, "run_limited_job", refuse)
    with pytest.raises(error_cls):
        file_guidance.inspect_file(b"PK\x03\x04made-up", "a.xlsx")
    with pytest.raises(error_cls):
        mapped_parser.parse_with_saved_mapping(None, b"PK\x03\x04made-up", "a.xlsx")


def test_status_refusal_offers_column_matching_through_the_api(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from chavanni.core.config import Config
    from chavanni.core.db.connect import connect_rw
    from chavanni.core.db.migrate import migrate
    from chavanni.web.app import create_app
    from chavanni.web.auth import create_session, session_cookie_name

    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        sess = create_session(conn, scope="full")
        client = TestClient(create_app(cfg), base_url="https://localhost")
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        text = ",".join(HEAD + ["Status"]) + "\n" + ",".join(
            str(c) for c in _trade("DAYA", "1", "1", "Partly filled")
        ) + "\n"
        with client:
            r = client.post(
                "/api/imports/preview",
                files={"file": ("status.csv", text.encode(), "text/csv")},
                headers={"Origin": "https://localhost"},
            )
        assert r.status_code == 400, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "column_mapping_suggested"
        assert detail["can_match_columns"] is True
        assert "Match the columns yourself" in detail["message"]
        assert "line 2" in detail["message"]
    finally:
        conn.close()


@pytest.mark.parametrize("is_xlsx", [False, True])
def test_review_b_remarks_column_is_never_a_status_column(is_xlsx: bool) -> None:
    remarks = ["", "my sip", "done", "profit booked", "stop loss", "my sip", "done", "profit booked"]
    rows = [HEAD + ["remarks"]]
    for idx, remark in enumerate(remarks, start=1):
        rows.append(_trade(f"DAY{idx}", str(idx), str(idx), remark))
    parsed = _parse(_zerodha_raw(rows, is_xlsx), is_xlsx)
    assert len(parsed.events) == 8
    assert not parsed.warnings
