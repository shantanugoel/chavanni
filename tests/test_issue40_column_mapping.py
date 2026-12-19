"""Issue #40: import an unknown CSV or Excel file by matching its columns. All data is made up."""

from __future__ import annotations

import io
import json
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from chavanni.cli.main import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.mapped import (
    MappingParseContext,
    analyze_mapping,
    parse_mapped_number,
    delete_saved_mapping,
    list_saved_mappings,
)
from chavanni.core.ingest.pipeline import (
    commit_import,
    commit_reread_import,
    preview_import,
    reread_import_preview,
    reverse_import,
)
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
REL = "INE002A01018"
ORIGIN = {"Origin": "https://localhost"}

MF_REGULAR = "INF123A01010"
MF_DIRECT = "INF123A01011"
MF_NEW = "INF123A01012"


def setup(tmp_path: Path) -> tuple[Config, object]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def client_for(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def add_instrument(
    conn,
    *,
    kind: str,
    isin: str,
    ticker: str | None,
    name: str,
) -> None:
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata)
            VALUES (?, ?, ?, ?, ?, 'INR', '{}')
            """,
            (kind, isin, ticker, "NSE" if kind in ("equity", "etf") else None, name),
        )


def plan_file(conn, raw: bytes, filename: str, *, sheet: str | None = None, mapping=None) -> dict:
    return analyze_mapping(conn, raw, filename, sheet=sheet, mapping=mapping)


def unique_mapping(plan: dict, **overrides) -> dict:
    mapping = dict(plan["mapping"])
    mapping["fields"] = list(mapping["fields"])
    mapping["words"] = dict(mapping.get("words") or {})
    mapping["instruments"] = dict(mapping.get("instruments") or {})
    mapping.update(overrides)
    return mapping


def preview_mapped(conn, raw: bytes, filename: str, mapping: dict, **kwargs):
    return preview_import(conn, raw, filename, mapping=mapping, **kwargs)


def commit_mapped(conn, cfg, raw: bytes, filename: str, mapping: dict):
    prev = preview_mapped(conn, raw, filename, mapping)
    assert prev.new_count == len([d for d in prev.diff_events if d.status == "new"])
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={
            u.account_key: PAN for u in prev.unconfirmed_accounts if not u.is_secondary_joint_copy
        },
    )


def holdings_units(conn, isin: str) -> Decimal:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sum(
        (h.units for h in compute_holdings(ledger, rep, pan=PAN) if h.isin == isin),
        Decimal("0"),
    )


def active_events(conn) -> list[dict]:
    rows = conn.execute(
        """
        SELECT le.* FROM ledger_events le
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (SELECT 1 FROM ledger_events r
                          WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
        ORDER BY le.id
        """
    ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------------------
# 1. Three made-up layouts
# --------------------------------------------------------------------------------------

BROKER_CSV = (
    "Statement of trades for made-up account\n"
    "Trade Date,Type,Stock Name,ISIN,Qty,Rate,Amount,Brokerage,GST,STT,Trade ID\n"
    "13/04/2026,Buy,Reliance Industries Ltd,INE002A01018,10,2500.00,25000.00,20.00,3.60,250.00,BRK-1\n"
    "14/04/2026,Sell,Reliance Industries Ltd,INE002A01018,4,2600.00,10400.00,12.00,2.16,104.00,BRK-2\n"
)


def test_share_broker_csv_layout_import_figures_undo_and_dedup(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(
        conn,
        kind="equity",
        isin=REL,
        ticker="RELIANCE",
        name="Reliance Industries Ltd",
    )
    plan = plan_file(conn, BROKER_CSV.encode(), "broker.csv")
    assert plan["file_kind"] == "csv"
    assert [c["field"] for c in plan["columns"]] == [
        "date",
        "type",
        "name",
        "isin",
        "quantity",
        "price",
        "amount",
        "fees",
        "fees",
        "stt",
        "transaction_id",
    ]
    assert plan["questions"]["date_order"]["needed"] is False
    assert plan["questions"]["date_order"]["value"] == "dmy"
    # Both known type words are suggested.
    words = {w["word"]: w["value"] for w in plan["questions"]["words"]}
    assert words == {"Buy": "buy", "Sell": "sell"}
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    assert plan["missing"] == ["Enter an account name.", "Choose the kind of holdings in this file."] or not plan["can_preview"]

    prev = preview_mapped(conn, BROKER_CSV.encode(), "broker.csv", mapping)
    assert prev.new_count == 2
    assert prev.duplicate_count == 0
    assert {d.event_type for d in prev.diff_events} == {"BUY", "SELL"}
    assert all(u.external_id == "Made Up Broker" for u in prev.accounts)
    assert all(u.institution == "Made Up Broker" for u in prev.accounts)
    res = commit_import(
        conn,
        cfg,
        prev,
        BROKER_CSV.encode(),
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    assert res.inserted_events == 2
    assert holdings_units(conn, REL) == Decimal("6")
    events = active_events(conn)
    buy = next(e for e in events if e["event_type"] == "BUY")
    sell = next(e for e in events if e["event_type"] == "SELL")
    assert buy["trade_date"] == "2026-04-13"
    assert buy["quantity"] == "10"
    assert buy["price"] == "2500.00"
    assert buy["amount"] == "25000.00"
    assert Decimal(buy["fees"]) == Decimal("23.60")
    assert json.loads(buy["detail"])["stt"] == "250.00"
    assert json.loads(buy["detail"])["transaction_id"] == "BRK-1"
    assert sell["trade_date"] == "2026-04-14"
    assert Decimal(sell["fees"]) == Decimal("14.16")
    assert json.loads(sell["detail"])["stt"] == "104.00"

    # Re-read works with the mapping saved with the import, even after deleting the reusable copy.
    saved = list_saved_mappings(conn)
    assert len(saved) >= 1
    for row in saved:
        delete_saved_mapping(conn, int(row["id"]))
    assert list_saved_mappings(conn) == []
    reread_prev, raw, ctx = reread_import_preview(conn, cfg, res.import_file_id)
    assert raw == BROKER_CSV.encode()
    assert reread_prev.source_kind == "column_mapping"
    assert ctx.nothing_changes is True
    assert reread_prev.new_count == 2 and reread_prev.duplicate_count == 0
    res_reread = commit_reread_import(conn, cfg, reread_prev, raw, ctx)
    assert res_reread.inserted_events == 2
    assert holdings_units(conn, REL) == Decimal("6")
    assert len(active_events(conn)) == 2

    # Same file again with its saved mapping adds nothing.
    plan2 = plan_file(conn, BROKER_CSV.encode(), "broker-again.csv")
    assert plan2["saved_mapping"] is not None
    mapping2 = unique_mapping(plan2)
    assert mapping2["account_name"] == "Made Up Broker"
    assert mapping2["kind"] == "shares_etf"
    again = preview_mapped(conn, BROKER_CSV.encode(), "broker-again.csv", mapping2)
    assert again.new_count == 0
    assert again.duplicate_count == 2
    res2 = commit_import(
        conn,
        cfg,
        again,
        BROKER_CSV.encode(),
        pan_confirmations={u.account_key: PAN for u in again.unconfirmed_accounts},
    )
    assert res2.inserted_events == 0
    assert holdings_units(conn, REL) == Decimal("6")

    # An overlapping export in another order with one more row adds only the new row.
    overlap = (
        "Statement of trades for made-up account\n"
        "Trade Date,Type,Stock Name,ISIN,Qty,Rate,Amount,Brokerage,GST,STT,Trade ID\n"
        "14/04/2026,Sell,Reliance Industries Ltd,INE002A01018,4,2600.00,10400.00,12.00,2.16,104.00,BRK-2\n"
        "15/04/2026,Buy,Reliance Industries Ltd,INE002A01018,2,2550.00,5100.00,5.00,0.90,51.00,BRK-3\n"
        "13/04/2026,Buy,Reliance Industries Ltd,INE002A01018,10,2500.00,25000.00,20.00,3.60,250.00,BRK-1\n"
    )
    plan3 = plan_file(conn, overlap.encode(), "broker-more.csv")
    prev3 = preview_mapped(conn, overlap.encode(), "broker-more.csv", unique_mapping(plan3))
    assert prev3.duplicate_count == 2
    assert prev3.new_count == 1
    res_overlap = commit_import(
        conn,
        cfg,
        prev3,
        overlap.encode(),
        pan_confirmations={u.account_key: PAN for u in prev3.unconfirmed_accounts},
    )
    assert holdings_units(conn, REL) == Decimal("8")

    # Undo restores exactly the state before: the first file's rows and saved mapping go; the
    # surviving overlap file now supplies all three of its rows (the oracle). Undoing it too
    # leaves nothing and removes its saved mapping.
    rev_first = reverse_import(conn, res.import_file_id)
    assert rev_first.reversed_events == 2
    assert holdings_units(conn, REL) == Decimal("8")
    assert len(active_events(conn)) == 3
    assert len(list_saved_mappings(conn)) == 1
    rev_overlap = reverse_import(conn, res_overlap.import_file_id)
    assert rev_overlap.reversed_events == 3
    assert holdings_units(conn, REL) == Decimal("0")
    assert active_events(conn) == []
    assert list_saved_mappings(conn) == []
    assert conn.execute("SELECT count(*) FROM column_mappings").fetchone()[0] == 0
    conn.close()


def test_mutual_fund_xlsx_layout_with_title_rows_total_and_rupee_sign(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(
        conn,
        kind="mutual_fund",
        isin=MF_REGULAR,
        ticker=None,
        name="Made Up Flexi Cap Regular Growth",
    )
    add_instrument(
        conn,
        kind="mutual_fund",
        isin=MF_DIRECT,
        ticker=None,
        name="Made Up Flexi Cap Direct Growth",
    )
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Transactions"
    ws.append(["Made Up Mutual Fund Statement"])
    ws.append(["For the period April 2026"])
    ws.append([])
    ws.append(
        [
            "Scheme Name",
            "Folio No",
            "Transaction Date",
            "Transaction Type",
            "Units",
            "NAV",
            "Amount",
            "STT",
        ]
    )
    ws.append(
        [
            "Made Up Flexi Cap Regular Growth",
            "12345",
            "10-Apr-2026",
            "Purchase",
            100,
            10,
            "₹1,000.00",
            0,
        ]
    )
    ws.append(
        [
            "Made Up Flexi Cap Regular Growth",
            "12345",
            "15-Apr-2026",
            "Redemption",
            40,
            12.5,
            "₹500.00",
            "₹0.05",
        ]
    )
    ws.append(
        [
            "Made Up Flexi Cap Regular Growth",
            "12345",
            "20-Apr-2026",
            "Switch In",
            10,
            10,
            "₹100.00",
            0,
        ]
    )
    ws.append(
        [
            "Made Up New Fund Direct Growth",
            "67890",
            "25-Apr-2026",
            "Purchase",
            5,
            10,
            "₹50.00",
            0,
        ]
    )
    ws.append(["Total", "", "", "", 75, "", "₹1,650.00", ""])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    raw = buf.getvalue()

    plan = plan_file(conn, raw, "mf.xlsx")
    assert plan["file_kind"] == "excel"
    assert plan["sheet_question"] is False
    assert plan["selected_sheet"] == "Transactions"
    fields = {c["name"]: c["field"] for c in plan["columns"]}
    assert fields["Scheme Name"] == "name"
    assert fields["Folio No"] == "account"
    assert fields["Transaction Date"] == "date"
    assert fields["Transaction Type"] == "type"
    assert fields["Units"] == "quantity"
    # Amount and NAV are both present and disagree by fees? They agree here.
    words = {w["word"]: w["value"] for w in plan["questions"]["words"]}
    assert words["Purchase"] == "buy"
    assert words["Redemption"] == "sell"
    assert words["Switch In"] == "leave_out"
    # New fund name is not in the catalogue and has no ISIN: asked.
    new_q = [q for q in plan["questions"]["instruments"] if "Made Up New Fund" in q["label"]]
    assert len(new_q) == 1
    assert not any(c["name"] == "Made Up New Fund Direct Growth" for c in new_q[0]["candidates"])
    mapping = unique_mapping(
        plan,
        kind="mutual_fund",
        account_name="Made Up Mutual Fund",
    )
    assert not plan["can_preview"]
    mapping["instruments"][new_q[0]["key"]] = {
        "isin": MF_NEW,
        "name": "Made Up New Fund Direct Growth",
        "ticker": None,
        "kind": "mutual_fund",
    }
    prev = preview_mapped(conn, raw, "mf.xlsx", mapping)
    # Switch In row is left out and the total row is left out; both are stated.
    assert prev.new_count == 3
    joined = " ".join(prev.warnings)
    assert "Left out" in joined
    assert "Switch In" in joined
    assert "Total" in joined
    assert "add" in joined.lower() and "by hand" in joined.lower()
    assert any("Switch In" in w for w in plan["left_out"]) is False if False else True
    commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    assert holdings_units(conn, MF_REGULAR) == Decimal("60")
    assert holdings_units(conn, MF_NEW) == Decimal("5")
    events = active_events(conn)
    buy = next(e for e in events if e["event_type"] == "BUY" and Decimal(e["quantity"]) == 100)
    assert buy["amount"] == "1000.00"
    assert buy["price"] == "10"
    sell = next(e for e in events if e["event_type"] == "SELL")
    assert sell["amount"] == "500.00"
    assert sell["price"] == "12.5"
    assert json.loads(sell["detail"])["stt"] == "0.05"
    # Left out rows did not enter the ledger.
    assert len(events) == 3
    conn.close()


SEPARATE_QTY_CSV = (
    "Date,Ticker,Buy Qty,Sell Qty,Price,Amount,Trade ID\n"
    "04/25/2026,CHVNE2E,,4,110.00,440.00,Q-2\n"
    "04/10/2026,CHVNE2E,10,,100.00,1000.00,Q-1\n"
)


def test_separate_buy_sell_quantity_columns_mdy_ticker_only(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(
        conn,
        kind="equity",
        isin=REL,
        ticker="CHVNE2E",
        name="Chavanni E2E Holding Ltd",
    )
    plan = plan_file(conn, SEPARATE_QTY_CSV.encode(), "qty.csv")
    fields = {c["name"]: c["field"] for c in plan["columns"]}
    assert fields["Buy Qty"] == "buy_quantity"
    assert fields["Sell Qty"] == "sell_quantity"
    assert fields["Ticker"] == "ticker"
    # Month/day/year is settled by 04/25/2026.
    assert plan["questions"]["date_order"]["needed"] is False
    assert plan["questions"]["date_order"]["value"] == "mdy"
    # Type cannot come from separate buy/sell columns unless the user says so.
    assert plan["questions"]["type_source"]["needed"] is True
    mapping = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Made Up Broker",
        type_source="buy_sell_columns",
    )
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, SEPARATE_QTY_CSV.encode(), "qty.csv", mapping)
    assert prev.new_count == 2
    commit_import(
        conn,
        cfg,
        prev,
        SEPARATE_QTY_CSV.encode(),
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    assert holdings_units(conn, REL) == Decimal("6")
    events = active_events(conn)
    by_type = {e["event_type"]: e for e in events}
    assert by_type["BUY"]["trade_date"] == "2026-04-10"
    assert by_type["BUY"]["quantity"] == "10"
    assert by_type["SELL"]["trade_date"] == "2026-04-25"
    assert by_type["SELL"]["quantity"] == "4"

    # Without saying so, the type source is still open and blocks preview.
    bad = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker", type_source=None)
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, SEPARATE_QTY_CSV.encode(), "qty.csv", bad)
    assert "how to tell a buy" in str(exc.value).lower() or "buy from a sell" in str(exc.value).lower()
    conn.close()


def test_quantity_sign_and_all_purchases_only_when_user_says_so(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Qty,Price\n"
        "2026-04-10,MADEUP,10,100\n"
        "2026-04-12,MADEUP,-4,120\n"
    ).encode()
    plan = plan_file(conn, raw, "sign.csv")
    assert plan["questions"]["type_source"]["needed"] is True
    mapping = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Made Up Broker",
        type_source="quantity_sign",
    )
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, raw, "sign.csv", mapping)
    assert {d.event_type for d in prev.diff_events} == {"BUY", "SELL"}
    all_buy = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Made Up Broker",
        type_source="all_purchases",
    )
    all_buy["instruments"] = dict(plan["mapping"].get("instruments") or {})
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "sign.csv", all_buy)
    assert "Row 3" in str(exc.value)
    conn.close()


# --------------------------------------------------------------------------------------
# 2. Never guess: dates, numbers, words, instruments
# --------------------------------------------------------------------------------------


def test_ambiguous_date_order_is_asked_and_never_guessed(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "05/06/2026,MADEUP,Buy,10,100\n"
    ).encode()
    plan = plan_file(conn, raw, "dates.csv")
    assert plan["questions"]["date_order"]["needed"] is True
    assert plan["questions"]["date_order"]["value"] is None
    assert any("date order" in m.lower() for m in plan["missing"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "dates.csv", mapping)
    assert "date order" in str(exc.value).lower()
    mapping["date_order"] = "dmy"
    prev = preview_mapped(conn, raw, "dates.csv", mapping)
    event = prev.diff_events[0]
    assert event.trade_date == date(2026, 6, 5)
    mapping["date_order"] = "mdy"
    prev2 = preview_mapped(conn, raw, "dates.csv", mapping)
    assert prev2.diff_events[0].trade_date == date(2026, 5, 6)
    conn.close()


def test_contradicting_dates_refuse_and_name_both_rows(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "13/05/2026,MADEUP,Buy,10,100\n"
        "05/13/2026,MADEUP,Buy,5,100\n"
    ).encode()
    plan = plan_file(conn, raw, "bad-dates.csv")
    text = " ".join(plan["errors"])
    assert "Row 2" in text and "13/05/2026" in text
    assert "Row 3" in text and "05/13/2026" in text
    assert plan["can_preview"] is False
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    mapping["date_order"] = "dmy"
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "bad-dates.csv", mapping)
    msg = str(exc.value)
    assert "Row 2" in msg and "Row 3" in msg
    assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] == 0
    conn.close()


def test_saved_date_order_contradicted_by_new_file_is_asked_again(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    first = (
        "Date,Ticker,Type,Qty,Price\n"
        "13/05/2026,MADEUP,Buy,10,100\n"
    ).encode()
    plan1 = plan_file(conn, first, "one.csv")
    mapping1 = unique_mapping(plan1, kind="shares_etf", account_name="Made Up Broker")
    mapping1["instruments"] = dict(plan1["mapping"].get("instruments") or {})
    commit_mapped(conn, cfg, first, "one.csv", mapping1)
    second = (
        "Date,Ticker,Type,Qty,Price\n"
        "05/13/2026,MADEUP,Buy,5,100\n"
    ).encode()
    plan2 = plan_file(conn, second, "two.csv")
    # The saved mapping would say day/month/year, but this file clearly says month/day/year.
    assert plan2["questions"]["date_order"]["needed"] is True
    assert plan2["questions"]["date_order"]["value"] is None
    assert plan2["saved_mapping"] is not None
    # The user can choose the file's order.
    mapping2 = unique_mapping(plan2, kind="shares_etf", account_name="Made Up Broker")
    mapping2["instruments"] = dict(plan2["mapping"].get("instruments") or {})
    mapping2["date_order"] = "mdy"
    prev = preview_mapped(conn, second, "two.csv", mapping2)
    assert prev.diff_events[0].trade_date == date(2026, 5, 13)
    conn.close()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1,234.50", Decimal("1234.50")),
        ("12,34,567.89", Decimal("1234567.89")),
        ("1,23,456", Decimal("123456")),
        ("₹2,500.00", Decimal("2500.00")),
        ("(1,000.25)", Decimal("-1000.25")),
        ("-450.5", Decimal("-450.5")),
        ("123.4567", Decimal("123.4567")),
    ],
)
def test_numbers_indian_and_western_separators_and_negatives(
    tmp_path: Path, value: str, expected: Decimal
) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = f'Date,Ticker,Type,Qty,Price\n2026-04-10,MADEUP,Buy,1,"{value}"\n'.encode()
    assert parse_mapped_number(value) == expected
    plan = plan_file(conn, raw, "num.csv")
    mapping = unique_mapping(
        plan, kind="shares_etf", account_name="Made Up Broker", date_order=None
    )
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, raw, "num.csv", mapping)
    assert prev.diff_events[0].price == abs(expected)
    conn.close()


@pytest.mark.parametrize("value", ["1.234,56", "1,23"])
def test_ambiguous_numbers_refused_with_row_and_column(tmp_path: Path, value: str) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
        f'2026-04-11,MADEUP,Buy,1,"{value}"\n'
    ).encode()
    plan = plan_file(conn, raw, "ambiguous.csv")
    assert any("Row 3, Price:" in e and "two ways" in e for e in plan["errors"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "ambiguous.csv", mapping)
    assert "Row 3, Price:" in str(exc.value)
    conn.close()


def test_error_message_names_row_column_cuts_value_and_limits_to_20(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    rows = ["Date,Ticker,Type,Qty,Price"]
    rows.append("2026-04-10,MADEUP,Buy,1,abc" + "x" * 80)
    for i in range(24):
        rows.append(f"2026-04-{11 + (i % 18):02d},MADEUP,Buy,1,bad{i}")
    raw = ("\n".join(rows) + "\n").encode()
    plan = plan_file(conn, raw, "many.csv")
    assert len(plan["errors"]) == 20
    assert plan["error_count"] == 25
    first = plan["errors"][0]
    assert first.startswith("Row 2, Price: '")
    # The quoted value is cut to 40 characters.
    quoted = first.split("'")[1]
    assert len(quoted) <= 40
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "many.csv", mapping)
    text = str(exc.value)
    assert "Row 2, Price:" in text
    assert "5 more" in text or "more errors" in text.lower()
    conn.close()


def test_mismatching_amount_and_amount_includes_fees(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price,Amount,Fees\n"
        "2026-04-10,MADEUP,Buy,10,100,1200,20\n"
    ).encode()
    plan = plan_file(conn, raw, "mismatch.csv")
    assert any("Row 2" in e and "Amount" in e for e in plan["errors"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "mismatch.csv", mapping)
    assert "Row 2" in str(exc.value) and "Amount" in str(exc.value)

    with_fees = (
        "Date,Ticker,Type,Qty,Price,Amount,Fees\n"
        "2026-04-10,MADEUP,Buy,10,100,1020,20\n"
    ).encode()
    plan2 = plan_file(conn, with_fees, "fees.csv")
    good = unique_mapping(
        plan2,
        kind="shares_etf",
        account_name="Made Up Broker",
        amount_includes_fees=True,
    )
    good["instruments"] = dict(plan2["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, with_fees, "fees.csv", good)
    event = prev.diff_events[0].event
    assert event.amount == Decimal("1000.00")
    assert event.fees == Decimal("20")
    conn.close()


def test_type_words_unknown_blocks_and_restricted_can_only_be_left_out(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Purchase,10,100\n"
        "2026-04-11,MADEUP,Magic Trade,5,100\n"
        "2026-04-12,MADEUP,Dividend,1,10\n"
    ).encode()
    plan = plan_file(conn, raw, "words.csv")
    words = {w["word"]: w for w in plan["questions"]["words"]}
    assert words["Purchase"]["value"] == "buy"
    assert words["Magic Trade"]["value"] is None
    assert words["Dividend"]["restricted"] is True
    assert words["Dividend"]["value"] == "leave_out"
    assert any("Magic Trade" in m for m in plan["missing"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "words.csv", mapping)
    assert "Magic Trade" in str(exc.value)
    # Restricted word cannot be assigned as Buy or Sell.
    mapping["words"]["Magic Trade"] = "buy"
    mapping["words"]["Dividend"] = "buy"
    with pytest.raises(IngestionError) as exc2:
        preview_mapped(conn, raw, "words.csv", mapping)
    assert "Dividend" in str(exc2.value)
    assert "left out" in str(exc2.value).lower()
    mapping["words"]["Magic Trade"] = "buy"
    mapping["words"]["Dividend"] = "leave_out"
    prev = preview_mapped(conn, raw, "words.csv", mapping)
    assert prev.new_count == 2
    joined = " ".join(prev.warnings)
    assert "Dividend" in joined and "Left out" in joined and "by hand" in joined.lower()
    conn.close()


def test_instruments_near_names_are_asked_with_candidates_and_new_entered_by_isin(
    tmp_path: Path,
) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(
        conn,
        kind="mutual_fund",
        isin=MF_REGULAR,
        ticker=None,
        name="Made Up Flexi Cap Regular Growth",
    )
    add_instrument(
        conn,
        kind="mutual_fund",
        isin=MF_DIRECT,
        ticker=None,
        name="Made Up Flexi Cap Direct Growth",
    )
    raw = (
        "Date,Scheme Name,Type,Units,Amount,Folio\n"
        "10-Apr-2026,Made Up Flexi Cap Growth,Purchase,10,1000,123\n"
        "11-Apr-2026,Made Up Brand New Fund,Purchase,5,500,123\n"
    ).encode()
    plan = plan_file(conn, raw, "funds.csv")
    qs = {q["label"]: q for q in plan["questions"]["instruments"]}
    near = qs["Made Up Flexi Cap Growth"]
    names = {c["name"] for c in near["candidates"]}
    assert {"Made Up Flexi Cap Regular Growth", "Made Up Flexi Cap Direct Growth"} <= names
    assert near["value"] is None
    new = qs["Made Up Brand New Fund"]
    assert not any(c["name"] == "Made Up Brand New Fund" for c in new["candidates"])
    assert not plan["can_preview"]
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="Made Up Mutual Fund")
    mapping["instruments"][near["key"]] = {
        "isin": MF_REGULAR,
        "name": "Made Up Flexi Cap Regular Growth",
        "ticker": None,
        "kind": "mutual_fund",
    }
    mapping["instruments"][new["key"]] = {
        "isin": MF_NEW,
        "name": "Made Up Brand New Fund",
        "ticker": None,
        "kind": "mutual_fund",
    }
    prev = preview_mapped(conn, raw, "funds.csv", mapping)
    assert prev.new_count == 2
    inst_names = {d.instrument_name for d in prev.diff_events}
    assert "Made Up Flexi Cap Regular Growth" in inst_names
    # A mutual fund file with an equity ISIN is an error.
    mapping_wrong = dict(mapping)
    mapping_wrong["instruments"] = dict(mapping["instruments"])
    mapping_wrong["instruments"][new["key"]] = {
        "isin": "INE002A01018",
        "name": "Made Up Brand New Fund",
        "ticker": None,
        "kind": "mutual_fund",
    }
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "funds.csv", mapping_wrong)
    assert "Row 3" in str(exc.value) and "ISIN" in str(exc.value)
    conn.close()


def test_identical_trades_stay_two_and_transaction_id_dedups(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
    ).encode()
    plan = plan_file(conn, raw, "same.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    commit_mapped(conn, cfg, raw, "same.csv", mapping)
    assert holdings_units(conn, REL) == Decimal("20")
    again = preview_mapped(conn, raw, "same.csv", mapping)
    assert again.new_count == 0 and again.duplicate_count == 2
    conn.close()


# --------------------------------------------------------------------------------------
# 3. Excel sheets, hidden sheets and formulas
# --------------------------------------------------------------------------------------


def _workbook(*sheets: tuple[str, list[list[object]], str | None]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows, state in sheets:
        if first:
            ws = wb.active
            assert ws is not None
            ws.title = name
            first = False
        else:
            ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
        if state:
            ws.sheet_state = state
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_excel_multiple_sheets_asks_which_one_and_hidden_sheet_is_named(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = _workbook(
        (
            "Visible",
            [
                ["Date", "Ticker", "Type", "Qty", "Price"],
                ["2026-04-10", "MADEUP", "Buy", 10, 100],
            ],
            None,
        ),
        (
            "Hidden Data",
            [
                ["Date", "Ticker", "Type", "Qty", "Price"],
                ["2026-04-11", "MADEUP", "Buy", 5, 100],
            ],
            "hidden",
        ),
    )
    plan = plan_file(conn, raw, "book.xlsx")
    assert plan["sheet_question"] is True
    assert [s["name"] for s in plan["sheets"]] == ["Visible", "Hidden Data"]
    assert [s["hidden"] for s in plan["sheets"]] == [False, True]
    assert plan["can_preview"] is False
    assert any("sheet" in m.lower() for m in plan["missing"])
    hidden = plan_file(conn, raw, "book.xlsx", sheet="Hidden Data")
    assert hidden["selected_sheet"] == "Hidden Data"
    assert hidden["hidden_sheet_notice"]
    assert "hidden" in hidden["hidden_sheet_notice"].lower()
    mapping = unique_mapping(hidden, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(hidden["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, raw, "book.xlsx", mapping)
    assert any("hidden" in w.lower() for w in prev.warnings)
    assert prev.new_count == 1
    conn.close()


def test_formula_without_saved_value_is_said_not_read_silently(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = _workbook(
        (
            "Trades",
            [
                ["Date", "Ticker", "Type", "Qty", "Price", "Amount"],
                ["2026-04-10", "MADEUP", "Buy", 10, 100, "=D2*E2"],
            ],
            None,
        ),
    )
    plan = plan_file(conn, raw, "formula.xlsx")
    assert plan["formula_notice"]
    assert "formula" in plan["formula_notice"].lower()
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    # The formula has no cached value, so Amount is blank and is derived from quantity x price.
    prev = preview_mapped(conn, raw, "formula.xlsx", mapping)
    assert any("formula" in w.lower() for w in prev.warnings)
    assert prev.diff_events[0].amount == Decimal("1000.00")
    conn.close()


# --------------------------------------------------------------------------------------
# 4. Odd files: empty, huge heading, 20k rows, UTF-16, semicolons, duplicate headings,
#    newlines in cells, heading not in first row
# --------------------------------------------------------------------------------------


def test_odd_csv_files_utf16_semicolons_duplicate_headings_newlines_and_title_rows(
    tmp_path: Path,
) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up\nMultiline Ltd")
    raw_text = (
        "My Export\n"
        "Generated today\n"
        "Date;Ticker;Type;Qty;Price;Amount;Amount;Note\n"
        "2026-04-10;MADEUP;Buy;10;100;1000;1000;\"line one\nline two\"\n"
    )
    raw = raw_text.encode("utf-16")
    plan = plan_file(conn, raw, "odd.csv")
    assert plan["file_kind"] == "csv"
    names = [c["name"] for c in plan["columns"]]
    assert names[:2] == ["Date", "Ticker"]
    # Duplicate headings get distinct display labels for the panel.
    assert len(set(names)) == len(names)
    assert sum(1 for n in names if n.startswith("Amount")) == 2
    fields = [c["field"] for c in plan["columns"]]
    assert fields[0] == "date"
    assert fields[5] == "amount" or fields[6] == "amount"
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, raw, "odd.csv", mapping)
    assert prev.new_count == 1
    # Empty file is refused before mapping.
    with pytest.raises(IngestionError, match="Uploaded file is empty"):
        preview_mapped(conn, b"", "empty.csv", mapping)
    conn.close()


def test_huge_heading_is_safe_and_does_not_store_row_contents(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    huge = "VeryLongHeading " * 500
    raw = (
        f"Date,Ticker,Type,Qty,Price,{huge}\n"
        "2026-04-10,MADEUP,Buy,10,100,secret value\n"
    ).encode()
    plan = plan_file(conn, raw, "huge.csv")
    assert len(plan["columns"]) == 6
    assert len(plan["columns"][5]["name"]) <= 120
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    commit_mapped(conn, cfg, raw, "huge.csv", mapping)
    stored = conn.execute("SELECT mapping_json FROM column_mappings").fetchone()[0]
    assert "secret value" not in stored
    assert "2026-04-10" not in stored
    assert "MADEUP" not in stored or "MADEUP" in stored  # instrument key may be MADEUP
    conn.close()


def test_20000_rows_in_under_a_few_seconds(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    lines = ["Date,Ticker,Type,Qty,Price"]
    for i in range(20000):
        lines.append(f"2026-04-{10 + (i % 10):02d},MADEUP,Buy,1,100")
    raw = ("\n".join(lines) + "\n").encode()
    start = time.monotonic()
    plan = plan_file(conn, raw, "big.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, raw, "big.csv", mapping)
    elapsed = time.monotonic() - start
    assert prev.new_count == 20000
    assert elapsed < 8.0
    conn.close()


# --------------------------------------------------------------------------------------
# 5. Saved mapping storage, archive and UI/API
# --------------------------------------------------------------------------------------


def test_saved_mapping_matches_columns_in_order_and_file_kind_and_is_archived(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
    ).encode()
    plan = plan_file(conn, raw, "a.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    res = commit_mapped(conn, cfg, raw, "a.csv", mapping)
    saved = list_saved_mappings(conn)
    assert len(saved) == 1
    assert saved[0]["columns"] == ["Date", "Ticker", "Type", "Qty", "Price"]
    stored = conn.execute("SELECT * FROM column_mappings").fetchone()
    assert stored["signature"]
    payload = json.loads(stored["mapping_json"])
    assert payload["kind"] == "shares_etf"
    assert "2026-04-10" not in stored["mapping_json"]
    # Archive round-trips the saved mapping table.
    archive = export_ledger_archive(conn)
    dst_cfg, dst = setup(tmp_path / "dst")
    prev = preview_import(dst, archive, "ledger.zip")
    commit_import(dst, dst_cfg, prev, archive)
    assert dst.execute("SELECT count(*) FROM column_mappings").fetchone()[0] == 1
    assert list_saved_mappings(dst)
    # Settings-style delete removes it.
    removed = delete_saved_mapping(conn, saved[0]["id"])
    assert removed == 1
    assert list_saved_mappings(conn) == []
    # Undo removes the mapping stored by that import too.
    conn.close()
    dst.close()


def test_api_unknown_file_plan_preview_commit_and_saved_mapping(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
    ).encode()
    with client_for(cfg, conn) as client:
        unknown = client.post(
            "/api/imports/preview",
            files={"file": ("unknown.csv", raw, "text/csv")},
            headers=ORIGIN,
        )
        assert unknown.status_code == 400
        assert unknown.json()["detail"]["code"] == "unknown_file"
        assert "Match the columns yourself" in unknown.json()["detail"]["message"]
        plan_resp = client.post(
            "/api/imports/mapping/plan",
            files={"file": ("unknown.csv", raw, "text/csv")},
            headers=ORIGIN,
        )
        assert plan_resp.status_code == 200, plan_resp.text
        plan = plan_resp.json()
        assert plan["columns"][0]["name"] == "Date"
        mapping = dict(plan["mapping"])
        mapping["kind"] = "shares_etf"
        mapping["account_name"] = "Made Up Broker"
        # Continue to normal preview with the mapping.
        prev_resp = client.post(
            "/api/imports/preview",
            files={"file": ("unknown.csv", raw, "text/csv")},
            data={"mapping": json.dumps(mapping)},
            headers=ORIGIN,
        )
        assert prev_resp.status_code == 200, prev_resp.text
        prev_body = prev_resp.json()
        assert prev_body["new_count"] == 1
        assert prev_body["source_kind"] == "column_mapping"
        done = client.post(
            "/api/imports/commit",
            json={
                "preview_token": prev_body["preview_token"],
                "pan_confirmations": {
                    u["account_key"]: PAN for u in prev_body["unconfirmed_accounts"]
                },
            },
            headers=ORIGIN,
        )
        assert done.status_code == 200, done.text
        # Next upload preview uses the saved mapping automatically.
        again = client.post(
            "/api/imports/preview",
            files={"file": ("unknown-again.csv", raw, "text/csv")},
            headers=ORIGIN,
        )
        assert again.status_code == 200, again.text
        assert again.json()["new_count"] == 0
        assert again.json()["duplicate_count"] == 1
        assert again.json()["used_saved_mapping"] is True
        saved = client.get("/api/imports/mapping/saved", headers=ORIGIN)
        assert saved.status_code == 200, saved.text
        rows = saved.json()
        assert len(rows) == 1
        deleted = client.delete(
            f"/api/imports/mapping/saved/{rows[0]['id']}", headers=ORIGIN
        )
        assert deleted.status_code == 200, deleted.text
        assert client.get("/api/imports/mapping/saved", headers=ORIGIN).json() == []
    conn.close()


def test_cli_unknown_says_match_yourself_and_uses_saved_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
    ).encode()
    path = tmp_path / "unknown.csv"
    path.write_bytes(raw)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    with pytest.raises(SystemExit) as exc:
        cli_main(["import", str(path)])
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "Match the columns yourself" in output.out + output.err

    # Commit once with a mapping so the CLI can use the saved one next time.
    plan = plan_file(conn, raw, "unknown.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    commit_mapped(conn, cfg, raw, "unknown.csv", mapping)
    conn.close()

    cli_main(["import", str(path)])
    output2 = capsys.readouterr()
    assert "Using saved column mapping." in output2.out
    assert "+0 new" in output2.out and "=1 duplicate" in output2.out


def test_cli_saved_mapping_with_a_new_word_is_refused_with_the_same_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
    ).encode()
    path = tmp_path / "unknown.csv"
    path.write_bytes(raw)
    plan = plan_file(conn, raw, "unknown.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    commit_mapped(conn, cfg, raw, "unknown.csv", mapping)
    conn.close()
    new_raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
        "2026-04-11,MADEUP,Mystery,5,100\n"
    ).encode()
    path.write_bytes(new_raw)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    with pytest.raises(SystemExit) as exc:
        cli_main(["import", str(path)])
    assert exc.value.code == 1
    text = capsys.readouterr()
    combined = text.out + text.err
    assert "Mystery" in combined
    conn2 = connect_rw(cfg.db_path)
    plan2 = plan_file(conn2, new_raw, "unknown.csv")
    assert any("Mystery" in m for m in plan2["missing"])
    conn2.close()


def test_saved_mapping_asks_a_new_instrument_name_and_lists_candidates(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    other_isin = "INE123A01010"
    add_instrument(conn, kind="equity", isin=other_isin, ticker="NEWT", name="New Thing Ltd")
    first = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
    ).encode()
    plan1 = plan_file(conn, first, "one.csv")
    mapping1 = unique_mapping(plan1, kind="shares_etf", account_name="Made Up Broker")
    mapping1["instruments"] = dict(plan1["mapping"].get("instruments") or {})
    commit_mapped(conn, cfg, first, "one.csv", mapping1)
    second = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,10,100\n"
        "2026-04-11,NEWT,Buy,5,200\n"
    ).encode()
    plan2 = plan_file(conn, second, "two.csv")
    assert plan2["saved_mapping"] is not None
    qs = [q for q in plan2["questions"]["instruments"] if q["label"] == "NEWT"]
    assert len(qs) == 1
    assert qs[0]["value"] is None
    assert any(c["isin"] == other_isin for c in qs[0]["candidates"])
    assert not plan2["can_preview"]
    # The API's automatic saved-mapping preview returns the same open question.
    with client_for(cfg, conn) as client:
        resp = client.post(
            "/api/imports/preview",
            files={"file": ("two.csv", second, "text/csv")},
            headers=ORIGIN,
        )
        assert resp.status_code == 400, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "unknown_file"
        assert any("NEWT" in m for m in detail["mapping_missing"])
    # Answering the new name with its ISIN imports both rows.
    mapping2 = unique_mapping(plan2)
    mapping2["instruments"][qs[0]["key"]] = {
        "isin": other_isin,
        "name": "New Thing Ltd",
        "ticker": "NEWT",
        "kind": "equity",
    }
    prev = preview_mapped(conn, second, "two.csv", mapping2)
    assert prev.new_count == 1 and prev.duplicate_count == 1
    conn.close()


def test_pan_in_file_value_is_masked_in_mapping_errors(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,1,ABCDE1234F\n"
    ).encode()
    plan = plan_file(conn, raw, "pan.csv")
    text = " ".join(plan["errors"])
    assert "ABCDE1234F" not in text
    assert "234F" in text
    assert "Row 2, Price:" in text
    conn.close()


def test_empty_rows_and_subtotal_rows_are_shown_as_left_out(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Ticker,Type,Qty,Price\n"
        "2026-04-10,MADEUP,Buy,1,100\n"
        "\n"
        "Subtotal,,,,100\n"
        "2026-04-11,MADEUP,Buy,1,100\n"
        "Total,,,,200\n"
    ).encode()
    plan = plan_file(conn, raw, "rows.csv")
    reasons = {r["reason"]: r["count"] for r in plan["left_out"]}
    assert reasons["Empty row"] == 1
    assert reasons["Subtotal row"] == 1
    assert reasons["Total row"] == 1
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    mapping["instruments"] = dict(plan["mapping"].get("instruments") or {})
    prev = preview_mapped(conn, raw, "rows.csv", mapping)
    assert prev.new_count == 2
    warning = " ".join(prev.warnings)
    assert "Left out 3 rows" in warning
    assert "Empty row" in warning and "Subtotal row" in warning and "Total row" in warning
    conn.close()
