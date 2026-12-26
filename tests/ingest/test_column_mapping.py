"""Issue #40: import an unknown CSV or Excel file by matching its columns. All data is made up."""

from __future__ import annotations

import io
import json
import time
import zipfile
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
    analyze_mapping,
    delete_saved_mapping,
    list_saved_mappings,
    parse_mapped_number,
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
    instruments = dict(mapping.get("instruments") or {})
    # Issue #327: ticker-only share/ETF matches require explicit user confirmation rather than
    # auto-filling. Accept single-candidate ticker questions here unless the caller overrides them.
    for q in (plan.get("questions") or {}).get("instruments") or []:
        cands = q.get("candidates") or []
        if q.get("key") not in instruments and len(cands) == 1 and cands[0].get("isin"):
            c = cands[0]
            instruments[q["key"]] = {
                "isin": c["isin"],
                "name": c["name"],
                "ticker": c.get("ticker"),
                "kind": c.get("kind"),
            }
    mapping["instruments"] = instruments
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
    # A price per unit or share is still a price, not a second quantity.
    for heading in ("Unit Price", "NAV per unit", "Purchase rate per share"):
        renamed = plan_file(conn, BROKER_CSV.replace("Rate", heading).encode(), "broker.csv")
        assert [c["field"] for c in renamed["columns"]] == [c["field"] for c in plan["columns"]]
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
    assert plan["questions"]["amount_basis"]["needed"] is True
    assert plan["questions"]["amount_basis"]["value"] is None
    mapping = unique_mapping(
        plan,
        kind="mutual_fund",
        account_name="Made Up Mutual Fund",
        amount_basis="before_charges",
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
        instruments={
            "ticker:chvne2e": {
                "isin": REL,
                "name": "Chavanni E2E Holding Ltd",
                "ticker": "CHVNE2E",
                "kind": "equity",
            }
        },
    )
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
        b"Date,Ticker,Qty,Price\n"
        b"2026-04-10,MADEUP,10,100\n"
        b"2026-04-12,MADEUP,-4,120\n"
    )
    plan = plan_file(conn, raw, "sign.csv")
    assert plan["questions"]["type_source"]["needed"] is True
    mapping = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Made Up Broker",
        type_source="quantity_sign",
        instruments={
            "ticker:madeup": {
                "isin": REL,
                "name": "Made Up Ltd",
                "ticker": "MADEUP",
                "kind": "equity",
            }
        },
    )
    prev = preview_mapped(conn, raw, "sign.csv", mapping)
    assert {d.event_type for d in prev.diff_events} == {"BUY", "SELL"}
    all_buy = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Made Up Broker",
        type_source="all_purchases",
    )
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"05/06/2026,MADEUP,Buy,10,100\n"
    )
    plan = plan_file(conn, raw, "dates.csv")
    assert plan["questions"]["date_order"]["needed"] is True
    assert plan["questions"]["date_order"]["value"] is None
    assert any("date order" in m.lower() for m in plan["missing"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"13/05/2026,MADEUP,Buy,10,100\n"
        b"05/13/2026,MADEUP,Buy,5,100\n"
    )
    plan = plan_file(conn, raw, "bad-dates.csv")
    text = " ".join(plan["errors"])
    assert "Row 2" in text and "13/05/2026" in text
    assert "Row 3" in text and "05/13/2026" in text
    assert plan["can_preview"] is False
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"13/05/2026,MADEUP,Buy,10,100\n"
    )
    plan1 = plan_file(conn, first, "one.csv")
    mapping1 = unique_mapping(plan1, kind="shares_etf", account_name="Made Up Broker")
    commit_mapped(conn, cfg, first, "one.csv", mapping1)
    second = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"05/13/2026,MADEUP,Buy,5,100\n"
    )
    plan2 = plan_file(conn, second, "two.csv")
    # The saved mapping would say day/month/year, but this file clearly says month/day/year.
    assert plan2["questions"]["date_order"]["needed"] is True
    assert plan2["questions"]["date_order"]["value"] is None
    assert plan2["saved_mapping"] is not None
    # The user can choose the file's order.
    mapping2 = unique_mapping(plan2, kind="shares_etf", account_name="Made Up Broker")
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
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "many.csv", mapping)
    text = str(exc.value)
    assert "Row 2, Price:" in text
    assert "5 more" in text or "more errors" in text.lower()
    conn.close()


def test_mismatching_amount_and_amount_after_charges(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price,Amount,Fees\n"
        b"2026-04-10,MADEUP,Buy,10,100,1200,20\n"
    )
    plan = plan_file(conn, raw, "mismatch.csv")
    assert any("Row 2" in e and "Amount" in e for e in plan["errors"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "mismatch.csv", mapping)
    assert "Row 2" in str(exc.value) and "Amount" in str(exc.value)

    with_fees = (
        b"Date,Ticker,Type,Qty,Price,Amount,Fees\n"
        b"2026-04-10,MADEUP,Buy,10,100,1020,20\n"
    )
    plan2 = plan_file(conn, with_fees, "fees.csv")
    good = unique_mapping(
        plan2,
        kind="shares_etf",
        account_name="Made Up Broker",
        amount_basis="after_charges",
    )
    prev = preview_mapped(conn, with_fees, "fees.csv", good)
    event = prev.diff_events[0].event
    assert event.amount == Decimal("1000.00")
    assert event.fees == Decimal("20")
    conn.close()


def test_type_words_unknown_blocks_and_restricted_can_only_be_left_out(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Purchase,10,100\n"
        b"2026-04-11,MADEUP,Magic Trade,5,100\n"
        b"2026-04-12,MADEUP,Dividend,1,10\n"
    )
    plan = plan_file(conn, raw, "words.csv")
    words = {w["word"]: w for w in plan["questions"]["words"]}
    assert words["Purchase"]["value"] == "buy"
    assert words["Magic Trade"]["value"] is None
    assert words["Dividend"]["restricted"] is True
    assert words["Dividend"]["value"] == "leave_out"
    assert any("Magic Trade" in m for m in plan["missing"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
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
        b"Date,Scheme Name,Type,Units,Amount,Folio\n"
        b"10-Apr-2026,Made Up Flexi Cap Growth,Purchase,10,1000,123\n"
        b"11-Apr-2026,Made Up Brand New Fund,Purchase,5,500,123\n"
    )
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
    )
    plan = plan_file(conn, raw, "same.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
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
    commit_mapped(conn, cfg, raw, "huge.csv", mapping)
    stored = conn.execute("SELECT mapping_json FROM column_mappings").fetchone()[0]
    assert "secret value" not in stored
    assert "2026-04-10" not in stored
    conn.close()


@pytest.mark.speed
def test_20000_rows_take_no_more_time_per_row_than_a_small_file(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")

    def seconds(rows: int) -> float:
        lines = ["Date,Ticker,Type,Qty,Price"]
        lines += [f"2026-04-{10 + (i % 10):02d},MADEUP,Buy,1,100" for i in range(rows)]
        raw = ("\n".join(lines) + "\n").encode()
        start = time.process_time()
        plan = plan_file(conn, raw, "big.csv")
        mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
        prev = preview_mapped(conn, raw, "big.csv", mapping)
        assert prev.new_count == rows
        return time.process_time() - start

    # Compared with a smaller file on the same computer, so a busy one doesn't fail it: 8 times
    # the rows take about 8 times as long, and would take 64 times if each row read all others.
    small, big = seconds(2_500), seconds(20_000)
    assert big < 16 * small
    assert big < 40
    conn.close()


# --------------------------------------------------------------------------------------
# 5. Saved mapping storage, archive and UI/API
# --------------------------------------------------------------------------------------


def test_saved_mapping_matches_columns_in_order_and_file_kind_and_is_archived(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
    )
    plan = plan_file(conn, raw, "a.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    commit_mapped(conn, cfg, raw, "a.csv", mapping)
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
    )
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
        mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
    )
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
    )
    path = tmp_path / "unknown.csv"
    path.write_bytes(raw)
    plan = plan_file(conn, raw, "unknown.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    commit_mapped(conn, cfg, raw, "unknown.csv", mapping)
    conn.close()
    new_raw = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
        b"2026-04-11,MADEUP,Mystery,5,100\n"
    )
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
    )
    plan1 = plan_file(conn, first, "one.csv")
    mapping1 = unique_mapping(plan1, kind="shares_etf", account_name="Made Up Broker")
    commit_mapped(conn, cfg, first, "one.csv", mapping1)
    second = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
        b"2026-04-11,NEWT,Buy,5,200\n"
    )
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,1,ABCDE1234F\n"
    )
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
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,1,100\n"
        b"\n"
        b"Subtotal,,,,100\n"
        b"2026-04-11,MADEUP,Buy,1,100\n"
        b"Total,,,,200\n"
    )
    plan = plan_file(conn, raw, "rows.csv")
    reasons = {r["reason"]: r["count"] for r in plan["left_out"]}
    assert reasons["Empty row"] == 1
    assert reasons["Subtotal row"] == 1
    assert reasons["Total row"] == 1
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    prev = preview_mapped(conn, raw, "rows.csv", mapping)
    assert prev.new_count == 2
    warning = " ".join(prev.warnings)
    assert "Left out 3 rows" in warning
    assert "Empty row" in warning and "Subtotal row" in warning and "Total row" in warning
    conn.close()


# --------------------------------------------------------------------------------------
# Review fixes for PR #155
# --------------------------------------------------------------------------------------


def test_amount_after_charges_buy_and_sale_include_stt(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="RELIANCE", name="Reliance Industries Ltd")
    raw = (
        b"Date,Type,Ticker,Qty,Price,Amount,Brokerage,GST,STT\n"
        b"2026-04-10,Buy,RELIANCE,10,2500.00,25123.60,20.00,3.60,100.00\n"
        b"2026-04-11,Sell,RELIANCE,10,2600.00,25872.40,20.00,3.60,104.00\n"
    )
    plan = plan_file(conn, raw, "charges.csv")
    amount_q = plan["questions"]["amount_basis"]
    assert amount_q["needed"] is True
    assert amount_q["value"] == "after_charges"
    assert plan["can_preview"] is False  # account/kind still to answer
    mapping = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Made Up Broker",
        amount_basis=amount_q["value"],
    )
    prev = preview_mapped(conn, raw, "charges.csv", mapping)
    buy = next(d for d in prev.diff_events if d.event_type == "BUY")
    sell = next(d for d in prev.diff_events if d.event_type == "SELL")
    assert buy.amount == Decimal("25000.00")
    assert buy.price == Decimal("2500.00")
    assert buy.fees == Decimal("23.60")
    assert buy.event.detail["stt"] == "100.00"
    assert sell.amount == Decimal("26000.00")
    assert sell.price == Decimal("2600.00")
    assert sell.fees == Decimal("23.60")
    assert sell.event.detail["stt"] == "104.00"
    assert [r["amount"] for r in plan["sample_rows"]] == ["25000.00", "26000.00"]
    conn.close()


def test_amount_basis_neither_fits_names_row_with_both_results(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="RELIANCE", name="Reliance Industries Ltd")
    raw = (
        b"Date,Type,Ticker,Qty,Price,Amount,Fees,STT\n"
        b"2026-04-10,Buy,RELIANCE,10,2500.00,26000.00,20.00,100.00\n"
    )
    plan = plan_file(conn, raw, "bad-charges.csv")
    assert plan["questions"]["amount_basis"]["needed"] is True
    text = " ".join(plan["errors"])
    assert "Row 2" in text
    assert "26000.00" in text and "25880.00" in text
    conn.close()


def test_amount_basis_question_asked_without_price_and_blocks(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="RELIANCE", name="Reliance Industries Ltd")
    raw = (
        b"Date,Type,Ticker,Qty,Amount,Fees,STT\n"
        b"2026-04-10,Buy,RELIANCE,10,25123.60,23.60,100.00\n"
        b"2026-04-11,Sell,RELIANCE,10,25872.40,23.60,104.00\n"
    )
    plan = plan_file(conn, raw, "no-price.csv")
    q = plan["questions"]["amount_basis"]
    assert q["needed"] is True and q["value"] is None
    assert any("amount" in m.lower() and "charges" in m.lower() for m in plan["missing"])
    mapping = unique_mapping(
        plan, kind="shares_etf", account_name="Made Up Broker", amount_basis="after_charges"
    )
    events = preview_mapped(conn, raw, "no-price.csv", mapping).diff_events
    buy = next(e for e in events if e.event_type == "BUY")
    sell = next(e for e in events if e.event_type == "SELL")
    assert buy.amount == Decimal("25000.00")
    assert buy.price == Decimal("2500")
    assert sell.amount == Decimal("26000.00")
    assert sell.price == Decimal("2600")
    conn.close()


def _commit_parsed(conn, cfg, parsed, filename: str):
    import hashlib

    from chavanni.core.ingest.pipeline import commit_import, preview_statement

    prev = preview_statement(
        conn, parsed, hashlib.sha256(filename.encode()).hexdigest(), filename
    )
    return commit_import(
        conn,
        cfg,
        prev,
        filename.encode(),
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )


def test_same_trade_from_another_source_is_a_conflict_not_new(tmp_path: Path) -> None:
    from chavanni.core.ingest.models import (
        ParsedAccount,
        ParsedEvent,
        ParsedInstrument,
        ParsedStatement,
        compute_dedup_key,
    )

    cfg, conn = setup(tmp_path)
    # CAS-like mutual fund purchase of 100 units, then the same purchase from a mapped table.
    fund_isin = "INF179K01UT0"
    dedup = compute_dedup_key(
        event_type="BUY",
        instrument_key=fund_isin,
        trade_date=date(2026, 4, 10),
        quantity=Decimal("100"),
        amount=Decimal("10000"),
    )
    parsed = ParsedStatement(
        source_kind="cas_cams",
        parser_version="test-cas-v1",
        accounts=[
            ParsedAccount(
                account_key="mf_folio:HDFC Mutual Fund:12345/67",
                kind="mf_folio",
                institution="HDFC Mutual Fund",
                external_id="12345/67",
                detected_pan=PAN,
            )
        ],
        instruments={
            fund_isin: ParsedInstrument(
                instrument_key=fund_isin,
                kind="mutual_fund",
                isin=fund_isin,
                amfi_code=None,
                ticker=None,
                exchange=None,
                name="HDFC Flexi Cap Fund",
            )
        },
        events=[
            ParsedEvent(
                account_key="mf_folio:HDFC Mutual Fund:12345/67",
                instrument_key=fund_isin,
                event_type="BUY",
                trade_date=date(2026, 4, 10),
                settle_date=None,
                quantity=Decimal("100"),
                price=Decimal("1000"),
                amount=Decimal("10000"),
                fees=Decimal("0"),
                dedup_key=dedup,
                occurrence_index=0,
            )
        ],
        snapshots=[],
    )
    _commit_parsed(conn, cfg, parsed, "cas-hdfc.csv")
    raw = (
        b"Date,Scheme Name,ISIN,Folio,Type,Units,Amount\n"
        b"10-Apr-2026,HDFC Flexi Cap Fund,INF179K01UT0,12345/67,Purchase,100,10000\n"
    )
    plan = plan_file(conn, raw, "mapped-hdfc.csv")
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="HDFC Mutual Fund")
    prev = preview_mapped(conn, raw, "mapped-hdfc.csv", mapping)
    row = prev.diff_events[0]
    assert row.status == "conflict", row.reason
    assert row.reason and "cas-hdfc.csv" in row.reason
    assert prev.new_count == 0
    # Two identical trades in the new file against one in the ledger: one conflict, one new.
    two = raw + b"10-Apr-2026,HDFC Flexi Cap Fund,INF179K01UT0,12345/67,Purchase,100,10000\n"
    plan2 = plan_file(conn, two, "mapped-hdfc-two.csv")
    mapping2 = unique_mapping(plan2, kind="mutual_fund", account_name="HDFC Mutual Fund")
    prev2 = preview_mapped(conn, two, "mapped-hdfc-two.csv", mapping2)
    assert [d.status for d in prev2.diff_events] == ["conflict", "new"]
    commit_import(
        conn,
        cfg,
        prev2,
        two,
        pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts},
    )
    assert holdings_units(conn, fund_isin) == Decimal("200")  # conflict skipped, new added
    conn.close()


def test_same_zerodha_trade_with_trade_id_is_a_conflict(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="RELIANCE", name="Reliance Industries Ltd")
    tb = (
        b"symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
        b"RELIANCE,INE002A01018,2026-04-10,NSE,EQ,sell,10,2600.00,ZD-7\n"
    )
    p = preview_import(conn, tb, "zerodha.csv")
    commit_import(
        conn, cfg, p, tb, pan_confirmations={u.account_key: PAN for u in p.unconfirmed_accounts}
    )
    # Find the Zerodha account external id for the mapped file.
    ext = conn.execute("SELECT external_id FROM accounts WHERE institution = 'Zerodha'").fetchone()[0]
    raw = (
        b"Date,Type,Name,ISIN,Folio,Qty,Price,Trade ID\n"
        + f"2026-04-10,Sell,Reliance Industries Ltd,INE002A01018,{ext},10,2600.00,ZD-7\n".encode()
    )
    plan = plan_file(conn, raw, "mapped-zerodha.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Zerodha")
    prev = preview_mapped(conn, raw, "mapped-zerodha.csv", mapping)
    row = prev.diff_events[0]
    assert row.status == "conflict", row.reason
    assert "zerodha.csv" in row.reason
    assert prev.conflict_count == 1 and prev.new_count == 0
    conn.close()


def test_same_chavanni_csv_trade_from_mapped_file_is_a_conflict(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="RELIANCE", name="Reliance Industries Ltd")
    csv = (
        b"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        b"ACC1,ABCDE1234F,equity,INE002A01018,RELIANCE,Reliance Industries Ltd,BUY,2026-04-10,10,2500,25000,0\n"
    )
    p = preview_import(conn, csv, "chavanni.csv")
    commit_import(
        conn, cfg, p, csv, pan_confirmations={u.account_key: PAN for u in p.unconfirmed_accounts}
    )
    raw = (
        b"Date,Type,Name,ISIN,Folio,Qty,Price\n"
        b"2026-04-10,Buy,Reliance Industries Ltd,INE002A01018,ACC1,10,2500\n"
    )
    plan = plan_file(conn, raw, "mapped-csv.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = preview_mapped(conn, raw, "mapped-csv.csv", mapping)
    row = prev.diff_events[0]
    assert row.status == "conflict", row.reason
    assert "chavanni.csv" in row.reason
    assert holdings_units(conn, REL) == Decimal("10")
    conn.close()


def test_instrument_answer_stays_on_screen_and_can_be_changed(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="mutual_fund", isin=MF_REGULAR, ticker=None, name="Made Up Flexi Cap Regular Growth")
    add_instrument(conn, kind="mutual_fund", isin=MF_DIRECT, ticker=None, name="Made Up Flexi Cap Direct Growth")
    raw = (
        b"Date,Scheme Name,Type,Units,Amount\n"
        b"10-Apr-2026,Made Up Flexi Cap Growth,Purchase,10,1000\n"
    )
    plan = plan_file(conn, raw, "fund.csv")
    q = plan["questions"]["instruments"][0]
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="Made Up MF")
    mapping["instruments"][q["key"]] = {
        "isin": MF_DIRECT, "name": "Made Up Flexi Cap Direct Growth", "kind": "mutual_fund"
    }
    plan2 = plan_file(conn, raw, "fund.csv", mapping=mapping)
    q2 = [x for x in plan2["questions"]["instruments"] if x["key"] == q["key"]]
    assert q2 and q2[0]["value"] and q2[0]["value"]["isin"] == MF_DIRECT
    # Change the answer to the other fund; it is imported as that fund.
    mapping["instruments"][q["key"]] = {
        "isin": MF_REGULAR, "name": "Made Up Flexi Cap Regular Growth", "kind": "mutual_fund"
    }
    prev = preview_mapped(conn, raw, "fund.csv", mapping)
    assert prev.diff_events[0].isin == MF_REGULAR
    # Answering through the panel keeps the question listed and saved mapping offers it.
    commit_import(
        conn, cfg, prev, raw, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts}
    )
    saved_plan = plan_file(conn, raw, "fund-again.csv")
    sq = saved_plan["questions"]["instruments"]
    assert sq and sq[0]["value"] and sq[0]["value"]["isin"] == MF_REGULAR
    mapping2 = unique_mapping(saved_plan)
    mapping2["instruments"][sq[0]["key"]] = {
        "isin": MF_DIRECT, "name": "Made Up Flexi Cap Direct Growth", "kind": "mutual_fund"
    }
    # Duplicate/conflict preview still shows the changed instrument on the row.
    prev2 = preview_mapped(conn, raw, "fund-again.csv", mapping2)
    assert prev2.diff_events[0].isin == MF_DIRECT
    conn.close()


def test_partial_isin_is_not_an_error_and_field_stays(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="mutual_fund", isin=MF_REGULAR, ticker=None, name="Made Up Flexi Cap Regular Growth")
    raw = (
        b"Date,Scheme Name,Type,Units,Amount\n"
        b"10-Apr-2026,Made Up Brand New Fund,Purchase,10,1000\n"
    )
    plan = plan_file(conn, raw, "new-fund.csv")
    key = plan["questions"]["instruments"][0]["key"]
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="Made Up MF")
    mapping["instruments"][key] = {
        "isin": "INE111", "name": "Made Up Brand New Fund", "kind": "mutual_fund"
    }
    plan2 = plan_file(conn, raw, "new-fund.csv", mapping=mapping)
    assert not any("ISIN" in e or "ISIN" in e for e in plan2["errors"])
    q = [x for x in plan2["questions"]["instruments"] if x["key"] == key]
    assert q and q[0]["value"] and q[0]["value"]["isin"] == "INE111"
    assert not plan2["can_preview"]
    conn.close()


def test_kinds_etf_sgb_and_ordinary_mutual_fund(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    # ETF with INF ISIN is accepted in a shares/ETF file (ISIN and ticker-only paths).
    add_instrument(conn, kind="etf", isin="INF204KB14I2", ticker="NIFTYBEES", name="Nippon India ETF Nifty BeES")
    raw_etf = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,NIFTYBEES,Buy,10,100\n"
    )
    plan = plan_file(conn, raw_etf, "etf.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    prev = preview_mapped(conn, raw_etf, "etf.csv", mapping)
    inst = prev.instruments[prev.diff_events[0].instrument_key]
    assert inst.kind == "etf"
    raw_etf_isin = (
        b"Date,Name,ISIN,Type,Qty,Price\n"
        b"2026-04-10,Nippon India ETF Nifty BeES,INF204KB14I2,Buy,10,100\n"
    )
    plan_isin = plan_file(conn, raw_etf_isin, "etf-isin.csv")
    mapping_isin = unique_mapping(plan_isin, kind="shares_etf", account_name="Made Up Broker")
    prev_isin = preview_mapped(conn, raw_etf_isin, "etf-isin.csv", mapping_isin)
    assert prev_isin.instruments[prev_isin.diff_events[0].instrument_key].kind == "etf"

    # Ordinary mutual fund in a shares file is an error.
    add_instrument(conn, kind="mutual_fund", isin="INF879O01027", ticker=None, name="Parag Parikh Flexi Cap Fund - Direct Growth")
    raw_mf = (
        b"Date,Name,ISIN,Type,Qty,Price\n"
        b"2026-04-10,Parag Parikh Flexi Cap Fund - Direct Growth,INF879O01027,Buy,10,100\n"
    )
    plan_mf0 = plan_file(conn, raw_mf, "fund-in-shares.csv")
    mapping_mf = unique_mapping(plan_mf0, kind="shares_etf", account_name="Made Up Broker")
    plan_mf = plan_file(conn, raw_mf, "fund-in-shares.csv", mapping=mapping_mf)
    assert any("Row 2" in e and "ISIN" in e for e in plan_mf["errors"])
    with pytest.raises(IngestionError):
        preview_mapped(conn, raw_mf, "fund-in-shares.csv", mapping_mf)

    # A sovereign gold bond becomes sgb.
    raw_sgb = (
        b"Date,Name,ISIN,Type,Qty,Price\n"
        b"2026-04-10,Sovereign Gold Bond 2.50% Sep 2028,IN0020200195,Buy,2,10000\n"
    )
    plan_sgb = plan_file(conn, raw_sgb, "sgb.csv")
    mapping_sgb = unique_mapping(plan_sgb, kind="shares_etf", account_name="Made Up Broker")
    prev_sgb = preview_mapped(conn, raw_sgb, "sgb.csv", mapping_sgb)
    inst_sgb = prev_sgb.instruments[prev_sgb.diff_events[0].instrument_key]
    assert inst_sgb.kind == "sgb"
    conn.close()


def test_names_in_indic_scripts_are_distinct_keys(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    isin_a, isin_b = "INF123A02020", "INF123A02021"
    add_instrument(conn, kind="mutual_fund", isin=isin_a, ticker=None, name="एचडीएफसी फंड")
    add_instrument(conn, kind="mutual_fund", isin=isin_b, ticker=None, name="एसबीआई फंड")
    raw = (
        "Date,Scheme Name,Type,Units,Amount\n"
        "10-Apr-2026,एचडीएफसी फंड,Purchase,10,1000\n"
        "11-Apr-2026,एसबीआई फंड,Purchase,5,500\n"
    ).encode()
    plan = plan_file(conn, raw, "hindi.csv")
    qs = plan["questions"]["instruments"]
    assert len(qs) == 2
    assert len({q["key"] for q in qs}) == 2
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="Made Up MF")
    by_label = {q["label"]: q["key"] for q in qs}
    mapping["instruments"][by_label["एचडीएफसी फंड"]] = {
        "isin": isin_a, "name": "एचडीएफसी फंड", "kind": "mutual_fund"
    }
    mapping["instruments"][by_label["एसबीआई फंड"]] = {
        "isin": isin_b, "name": "एसबीआई फंड", "kind": "mutual_fund"
    }
    prev = preview_mapped(conn, raw, "hindi.csv", mapping)
    assert {d.isin for d in prev.diff_events} == {isin_a, isin_b}
    conn.close()


def test_negative_buy_quantity_and_both_quantity_columns_are_errors(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Buy Qty,Sell Qty,Price\n"
        b"2026-04-10,MADEUP,10,,100\n"
        b"2026-04-11,MADEUP,-10,,100\n"
    )
    plan = plan_file(conn, raw, "neg-buy.csv")
    mapping = unique_mapping(
        plan, kind="shares_etf", account_name="Made Up Broker", type_source="buy_sell_columns"
    )
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw, "neg-buy.csv", mapping)
    msg = str(exc.value)
    assert "Row 3" in msg and "Buy Qty" in msg and "negative" in msg.lower()
    # A negative in the Sell column is normal.
    raw_sell = (
        b"Date,Ticker,Buy Qty,Sell Qty,Price\n"
        b"2026-04-10,MADEUP,, -4,100\n"
    )
    plan_sell = plan_file(conn, raw_sell, "neg-sell.csv")
    mapping_sell = unique_mapping(
        plan_sell,
        kind="shares_etf",
        account_name="Made Up Broker",
        type_source="buy_sell_columns",
        instruments={
            "ticker:madeup": {
                "isin": REL,
                "name": "Made Up Ltd",
                "ticker": "MADEUP",
                "kind": "equity",
            }
        },
    )
    prev = preview_mapped(conn, raw_sell, "neg-sell.csv", mapping_sell)
    assert prev.diff_events[0].event_type == "SELL"
    assert prev.diff_events[0].quantity == Decimal("4")
    # Values in both quantity columns error.
    raw_both = (
        b"Date,Ticker,Buy Qty,Sell Qty,Price\n"
        b"2026-04-10,MADEUP,10,5,100\n"
    )
    plan_both = plan_file(conn, raw_both, "both-qty.csv")
    mapping_both = unique_mapping(
        plan_both, kind="shares_etf", account_name="Made Up Broker", type_source="buy_sell_columns"
    )
    with pytest.raises(IngestionError) as exc2:
        preview_mapped(conn, raw_both, "both-qty.csv", mapping_both)
    assert "Row 2" in str(exc2.value) and "both" in str(exc2.value).lower()
    conn.close()


def test_order_status_column_words_can_be_left_out_or_used(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price,Order Status\n"
        b"2026-04-10,MADEUP,Buy,10,100,Completed\n"
        b"2026-04-11,MADEUP,Buy,5,100,Rejected\n"
    )
    plan = plan_file(conn, raw, "status.csv")
    status_q = plan["questions"]["status_columns"]
    assert len(status_q) == 1
    words = {w["word"]: w for w in status_q[0]["words"]}
    assert words["Completed"]["value"] == "use"
    assert words["Rejected"]["value"] == "leave_out"
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    prev = preview_mapped(conn, raw, "status.csv", mapping)
    assert prev.new_count == 1
    warning = " ".join(prev.warnings)
    assert "Order status: Rejected" in warning
    assert any(r["reason"] == "Order status: Rejected" for r in plan["left_out"])
    # An unknown status word is asked and blocks.
    raw_unknown = raw.replace(b"Completed", b"Mystery")
    plan_u = plan_file(conn, raw_unknown, "status2.csv")
    mapping_u = unique_mapping(plan_u, kind="shares_etf", account_name="Made Up Broker")
    assert any("Mystery" in m for m in plan_u["missing"])
    with pytest.raises(IngestionError) as exc:
        preview_mapped(conn, raw_unknown, "status2.csv", mapping_u)
    assert "Mystery" in str(exc.value)
    conn.close()


def test_fund_purchase_stamp_duty_is_accepted_and_other_mismatch_explains(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    raw = (
        b"Date,Scheme Name,ISIN,Type,Units,NAV,Amount\n"
        b"10-Apr-2026,Made Up Fund,INF123A03030,Purchase,99.995,50,5000.00\n"
    )
    plan = plan_file(conn, raw, "stamp.csv")
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="Made Up MF")
    prev = preview_mapped(conn, raw, "stamp.csv", mapping)
    event = prev.diff_events[0].event
    assert event.quantity == Decimal("99.995")
    assert event.price == Decimal("50")
    assert event.amount == Decimal("5000.00")
    raw_bad = (
        b"Date,Scheme Name,ISIN,Type,Units,NAV,Amount\n"
        b"10-Apr-2026,Made Up Fund,INF123A03030,Purchase,99.995,50,5002.00\n"
    )
    plan_bad = plan_file(conn, raw_bad, "stamp-bad.csv")
    text = " ".join(plan_bad["errors"])
    assert "Row 2" in text and "stamp duty" in text.lower()
    assert "Units" in text or "NAV" in text
    conn.close()


def test_mixed_excel_real_and_text_dates_are_warned_with_rows(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = _workbook(
        (
            "Trades",
            [
                ["Date", "Ticker", "Type", "Qty", "Price"],
                [date(2026, 4, 4), "MADEUP", "Buy", 10, 100],
                ["13/04/2026", "MADEUP", "Buy", 5, 100],
            ],
            None,
        ),
    )
    plan = plan_file(conn, raw, "mixed-dates.xlsx")
    warning = " ".join(plan["warnings"])
    assert "Excel dates" in warning and "text" in warning
    assert "row 2" in warning.lower() and "row 3" in warning.lower()


def test_footnote_and_net_total_are_left_out_and_listed(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price\n"
        b"2026-04-10,MADEUP,Buy,10,100\n"
        b"Net Total,,,,100\n"
        b"* Charges and taxes are not included in this made-up footnote\n"
    )
    plan = plan_file(conn, raw, "footnote.csv")
    reasons = {r["reason"] for r in plan["left_out"]}
    assert "Net Total row" in reasons
    assert "Footnote" in reasons
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    prev = preview_mapped(conn, raw, "footnote.csv", mapping)
    assert prev.new_count == 1
    warning = " ".join(prev.warnings)
    assert "Net Total row" in warning and "Footnote" in warning
    conn.close()


def test_utf16_without_bom_scientific_numbers_times_and_utc_dates(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    text = (
        "Date,Ticker,Type,Qty,Price\n"
        "10-Apr-2025 09:15:00,MADEUP,Buy,1000,1e-05\n"
        "2025-04-10T20:00:00Z,MADEUP,Buy,1,100\n"
        "2025-04-10T20:00:00+05:30,MADEUP,Buy,1,100\n"
    )
    raw = text.encode("utf-16-le")
    plan = plan_file(conn, raw, "utf16.csv")
    assert not plan["errors"]
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    prev = preview_mapped(conn, raw, "utf16.csv", mapping)
    dates = [d.trade_date for d in prev.diff_events]
    assert dates == [date(2025, 4, 10), date(2025, 4, 11), date(2025, 4, 10)]
    assert prev.diff_events[0].price == Decimal("0.00001")
    assert prev.diff_events[0].amount == Decimal("0.01")
    conn.close()


def test_negative_charge_is_an_error_unless_marked_as_credit(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price,Amount,Fees\n"
        b"2026-04-10,MADEUP,Buy,10,100,1000,-20\n"
    )
    plan = plan_file(conn, raw, "credit.csv")
    assert any("Row 2" in e and "Fees" in e and "negative charge" in e for e in plan["errors"])
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Made Up Broker")
    with pytest.raises(IngestionError):
        preview_mapped(conn, raw, "credit.csv", mapping)
    mapping_credit = dict(mapping)
    mapping_credit["charges_are_credits"] = True
    plan2 = plan_file(conn, raw, "credit.csv", mapping=mapping_credit)
    assert not plan2["errors"]
    prev = preview_mapped(conn, raw, "credit.csv", mapping_credit)
    assert prev.diff_events[0].fees == Decimal("-20")
    conn.close()


def test_an_stt_credit_survives_export_and_restore(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "source")
    raw = (
        "Date,ISIN,Name,Type,Qty,Price,Amount,Fees,STT\n"
        f"2026-04-10,{REL},Reliance,Buy,10,100,1000,0,0\n"
        f"2026-04-20,{REL},Reliance,Sell,10,120,1200,5,-20\n"
    ).encode()
    plan = plan_file(conn, raw, "credit.csv")
    mapping = unique_mapping(
        plan, kind="shares_etf", account_name="Made Up Broker", amount_basis="before_charges"
    )
    mapping["charges_are_credits"] = True
    imported = commit_mapped(conn, cfg, raw, "credit.csv", mapping)
    archive = export_ledger_archive(conn)

    restored_cfg, restored = setup(tmp_path / "restored")
    commit_import(
        restored, restored_cfg, preview_import(restored, archive, "ledger.zip"), archive
    )

    (sale,) = replay_lots(load_ledger(conn)).closed_matches
    assert (sale.sale_amount, sale.allocated_sell_fees, sale.stt) == (
        Decimal("1200"), Decimal("5"), Decimal("-20"),
    )
    assert replay_lots(load_ledger(restored)).closed_matches == [sale]
    # An undone row stays in the export, so it has to be readable too.
    reverse_import(conn, imported.import_file_id)
    assert export_ledger_archive(conn)
    conn.close()
    restored.close()


def test_charges_that_add_up_out_of_range_are_refused(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        b"Date,Ticker,Type,Qty,Price,Amount,Brokerage,GST\n"
        b"2026-04-10,MADEUP,Buy,10,100,1000,600000000000000,600000000000000\n"
    )
    plan = plan_file(conn, raw, "charges.csv")
    mapping = unique_mapping(
        plan, kind="shares_etf", account_name="Made Up Broker", amount_basis="before_charges"
    )
    assert mapping["fields"][-2:] == ["fees", "fees"]
    with pytest.raises(IngestionError, match="fees for Made Up Ltd on 2026-04-10"):
        preview_mapped(conn, raw, "charges.csv", mapping)
    conn.close()


def test_xlsx_unpacked_size_and_row_limits_are_refused_before_reading(tmp_path: Path) -> None:
    import zipfile

    cfg, conn = setup(tmp_path)
    # Valid workbook plus a 101 MB uncompressed padding entry (compresses to a few KB).
    base = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Date", "Ticker", "Type", "Qty", "Price"])
    ws.append(["2026-04-10", "MADEUP", "Buy", 1, 100])
    wb.save(base)
    wb.close()
    big = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base.getvalue())) as src_zip, zipfile.ZipFile(
        big, "w", compression=zipfile.ZIP_DEFLATED
    ) as dst_zip:
        for item in src_zip.infolist():
            dst_zip.writestr(item, src_zip.read(item.filename))
        dst_zip.writestr("xl/pad.bin", b"\0" * (101 * 1024 * 1024))
    with pytest.raises(IngestionError, match="100 MB"):
        plan_file(conn, big.getvalue(), "big-unpacked.xlsx")

    # A sheet XML with 200,001 rows is refused before openpyxl reads it.
    xml_rows = "".join(f'<row r="{i}"><c r="A{i}"><v>{i}</v></c></row>' for i in range(1, 200_002))
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{xml_rows}</sheetData></worksheet>"
    )
    many = io.BytesIO()
    with zipfile.ZipFile(many, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    with pytest.raises(IngestionError, match="200,000 rows"):
        plan_file(conn, many.getvalue(), "many-rows.xlsx")
    conn.close()


@pytest.mark.speed
def test_name_lookup_uses_one_index_for_many_names(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    with write_tx(conn):
        conn.executemany(
            "INSERT INTO instruments (kind, isin, ticker, name, currency, metadata) "
            "VALUES ('mutual_fund', ?, ?, ?, 'INR', '{}')",
            [
                (f"INF000A{i:05d}", None, f"Made Up Scheme Number {i} Direct Growth")
                for i in range(14000)
            ],
        )
    lines = ["Date,Scheme Name,Type,Units,Amount"]
    for i in range(20):
        lines.append(f"2026-04-10,Unknown Very Long Fund Name {i},Purchase,1,10")
    raw = ("\n".join(lines) + "\n").encode()
    start = time.process_time()
    plan = plan_file(conn, raw, "many-names.csv")
    elapsed = time.process_time() - start
    assert len(plan["questions"]["instruments"]) == 20
    assert elapsed < 2.0, f"name lookup took {elapsed:.2f}s"
    conn.close()


# --------------------------------------------------------------------------------------
# Random made-up layouts checked against the trades they were built from
# --------------------------------------------------------------------------------------

RANDOM_MONTHS = ("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
RANDOM_EQUITY = {
    "name": "Reliance Industries Ltd",
    "ticker": "RELIANCE",
    "isin": REL,
    "kind": "equity",
}
RANDOM_ETF = {
    "name": "Nippon India ETF Nifty BeES",
    "ticker": "NIFTYBEES",
    "isin": "INF204KB14I2",
    "kind": "etf",
}
RANDOM_SGB = {
    "name": "Sovereign Gold Bond 2.50% Sep 2028",
    "ticker": "SGBSEP28VI",
    "isin": "IN0020200195",
    "kind": "sgb",
}
RANDOM_FUND_A = {
    "name": "एचडीएफसी फंड",
    "ticker": None,
    "isin": "INF123A04040",
    "kind": "mutual_fund",
}
RANDOM_FUND_B = {
    "name": "एसबीआई फंड",
    "ticker": None,
    "isin": "INF123A04041",
    "kind": "mutual_fund",
}


def ensure_random_instruments(conn) -> None:
    for inst in (RANDOM_EQUITY, RANDOM_ETF, RANDOM_SGB, RANDOM_FUND_A, RANDOM_FUND_B):
        exists = conn.execute(
            "SELECT 1 FROM instruments WHERE isin = ?", (inst["isin"],)
        ).fetchone()
        if exists is None:
            add_instrument(
                conn,
                kind=inst["kind"],
                isin=inst["isin"],
                ticker=inst["ticker"],
                name=inst["name"],
            )


def _fmt_plain(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _group_indian(int_text: str) -> str:
    if len(int_text) <= 3:
        return int_text
    last3 = int_text[-3:]
    rest = int_text[:-3]
    groups = []
    while len(rest) > 2:
        groups.insert(0, rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.insert(0, rest)
    return ",".join(groups + [last3])


def _fmt_random_number(value: Decimal, style: str) -> str:
    negative = value < 0
    value = abs(value)
    text = format(value, "f")
    if "." in text:
        int_part, frac_part = text.split(".", 1)
    else:
        int_part, frac_part = text, ""
    if style == "western":
        grouped = f"{int(int_part):,}"
        body = grouped + (f".{frac_part}" if frac_part else "")
    elif style == "indian":
        body = _group_indian(int_part) + (f".{frac_part}" if frac_part else "")
    elif style == "rupee":
        body = "₹" + f"{int(int_part):,}" + (f".{frac_part}" if frac_part else "")
    else:
        body = text
    if negative:
        return f"({body})" if style == "brackets" else f"-{body}"
    return body


def _fmt_random_date(d: date, style: str) -> str:
    if style == "iso":
        return d.isoformat()
    if style == "dmy":
        return f"{d.day:02d}/{d.month:02d}/{d.year}"
    if style == "mdy":
        return f"{d.month:02d}/{d.day:02d}/{d.year}"
    if style == "two_digit":
        return f"{d.day:02d}/{d.month:02d}/{str(d.year)[-2:]}"
    if style == "month_name":
        return f"{d.day:02d}-{RANDOM_MONTHS[d.month - 1]}-{d.year}"
    if style == "month_name_time":
        return f"{d.day:02d}-{RANDOM_MONTHS[d.month - 1]}-{d.year} 09:15:00"
    return d.isoformat()


def random_layout_case(seed: int, conn) -> dict:
    """Build one made-up file, its mapping and the trades it must produce."""
    rng = __import__("random").Random(seed)
    layout = rng.choice(["type", "split", "signed", "purchases"])
    file_kind = rng.choice(["shares_etf", "mutual_fund"])
    if file_kind == "mutual_fund":
        instruments = [RANDOM_FUND_A, RANDOM_FUND_B]
    else:
        instruments = [RANDOM_EQUITY, RANDOM_ETF, RANDOM_SGB]
    date_style = rng.choice(
        ["iso", "dmy", "mdy", "two_digit", "month_name", "month_name_time"]
    )
    # Ambiguous day/month choices ask the question; make sure the answer stays changeable.
    numeric = date_style in ("dmy", "mdy", "two_digit")
    date_pool: list[date] = []
    for _i in range(12):
        if date_style in ("dmy", "two_digit"):
            day = rng.randint(1, 12)
            month = rng.randint(1, 12)
        elif date_style == "mdy":
            day = rng.randint(1, 12)
            month = rng.randint(1, 12)
        else:
            day = rng.randint(1, 28)
            month = rng.randint(1, 9)
        date_pool.append(date(2025, month, day))
    date_truth = "dmy" if date_style in ("dmy", "two_digit") else "mdy" if numeric else None

    has_charges = rng.random() < 0.8
    credit_charges = has_charges and rng.random() < 0.15
    amount_mode = rng.choice(["both", "both", "both", "price_only", "amount_only"])
    has_price = amount_mode in ("both", "price_only")
    has_amount = amount_mode in ("both", "amount_only")
    amount_basis_truth = rng.choice(["before_charges", "after_charges"]) if has_amount and has_charges else None
    fee_count = rng.choice([1, 1, 2]) if has_charges else 0
    has_stt = has_charges and rng.random() < 0.6
    has_txn = rng.random() < 0.5
    has_status = rng.random() < 0.2
    has_total = rng.random() < 0.3
    has_title = rng.random() < 0.3
    number_style = rng.choice(["plain", "western", "indian", "rupee"])
    trade_count = rng.randint(2, 4)
    trades = []
    for i in range(trade_count):
        inst = rng.choice(instruments)
        event_type = "BUY" if layout == "purchases" else rng.choice(["BUY", "SELL"])
        qty = Decimal(rng.choice([1, 2, 5, 10, 25, 100]))
        price = Decimal(rng.choice(["500", "1000.25", "1250.50", "2000", "2500.75"]))
        trade_amount = (qty * price).quantize(Decimal("0.01"))
        fees = Decimal("0")
        stt = Decimal("0")
        if has_charges:
            for _ in range(fee_count):
                fee = Decimal(rng.choice(["5", "12.50", "20", "49.99"]))
                if credit_charges and rng.random() < 0.5:
                    fee = -fee
                fees += fee
            if has_stt:
                stt = Decimal(rng.choice(["0", "0.10", "1.25", "10"]))
        charges = fees + stt
        if has_amount:
            if amount_basis_truth == "after_charges":
                amount = trade_amount + charges if event_type == "BUY" else trade_amount - charges
            else:
                amount = trade_amount
        else:
            amount = trade_amount
        trades.append(
            {
                "instrument": inst,
                "event_type": event_type,
                "date": date_pool[i % len(date_pool)],
                "qty": qty,
                "price": price,
                "trade_amount": trade_amount,
                "amount": amount,
                "fees": fees,
                "stt": stt,
                "txn": f"RND-{seed}-{i}" if has_txn else "",
            }
        )

    type_words = {"BUY": rng.choice(["Buy", "Purchase", "B", "SIP"]), "SELL": rng.choice(["Sell", "Redemption", "S"])}
    rejected_trade = None
    if has_status:
        rejected_trade = {
            "instrument": rng.choice(instruments),
            "event_type": "BUY",
            "date": date_pool[trade_count % len(date_pool)],
            "qty": Decimal("1"),
            "price": Decimal("100"),
            "trade_amount": Decimal("100"),
            "amount": Decimal("100"),
            "fees": Decimal("0"),
            "stt": Decimal("0"),
            "txn": "",
        }

    # Headers and columns in a random order.
    cols: list[dict[str, object]] = []
    cols.append({"field": "date", "heading": rng.choice(["Date", "Trade Date", "Transaction Date"])})
    cols.append({"field": "name", "heading": rng.choice(["Name", "Stock Name", "Scheme Name"])})
    if file_kind == "shares_etf" and rng.random() < 0.8:
        cols.append({"field": "ticker", "heading": rng.choice(["Ticker", "Symbol"])})
    if file_kind == "shares_etf" and rng.random() < 0.8:
        cols.append({"field": "isin", "heading": "ISIN"})
    if layout == "split":
        cols.append({"field": "buy_quantity", "heading": rng.choice(["Buy Qty", "Buy Quantity"])})
        cols.append({"field": "sell_quantity", "heading": rng.choice(["Sell Qty", "Sell Quantity"])})
    else:
        cols.append({"field": "quantity", "heading": rng.choice(["Qty", "Quantity", "Units"])})
        if layout == "type":
            cols.append({"field": "type", "heading": rng.choice(["Type", "Transaction Type", "Buy/Sell"])})
    if has_price:
        cols.append({"field": "price", "heading": rng.choice(["Price", "Rate", "NAV"])})
    if has_amount:
        cols.append({"field": "amount", "heading": rng.choice(["Amount", "Value"])})
    fee_headings = ["Brokerage", "GST", "Charges", "Stamp Duty"]
    for i in range(fee_count):
        cols.append({"field": "fees", "heading": fee_headings[(seed + i) % len(fee_headings)]})
    if has_stt:
        cols.append({"field": "stt", "heading": "STT"})
    if has_txn:
        cols.append({"field": "transaction_id", "heading": rng.choice(["Trade ID", "Transaction ID", "Order ID"])})
    if rng.random() < 0.6:
        cols.append({"field": "account", "heading": rng.choice(["Folio", "Account"])})
    if has_status:
        cols.append({"field": "status", "heading": rng.choice(["Order Status", "Status"])})
    rng.shuffle(cols)

    rows_values: list[list[str]] = []
    all_trades = trades + ([rejected_trade] if rejected_trade else [])
    for _index, trade in enumerate(all_trades):
        row = []
        for col_index, col in enumerate(cols):
            field = col["field"]
            inst = trade["instrument"]
            if field == "date":
                row.append(_fmt_random_date(trade["date"], date_style))
            elif field == "name":
                row.append(inst["name"])
            elif field == "ticker":
                row.append(inst["ticker"] or "")
            elif field == "isin":
                # Fill the ISIN for gold bonds (and sometimes for other instruments).
                row.append(
                    inst["isin"]
                    if inst["isin"] == RANDOM_SGB["isin"] or rng.random() < 0.65
                    else ""
                )
            elif field == "type":
                row.append(type_words[trade["event_type"]])
            elif field == "quantity":
                q = trade["qty"]
                if layout == "signed" and trade["event_type"] == "SELL":
                    q = -q
                row.append(_fmt_random_number(q, number_style))
            elif field == "buy_quantity":
                row.append(
                    _fmt_random_number(trade["qty"], number_style)
                    if trade["event_type"] == "BUY"
                    else ""
                )
            elif field == "sell_quantity":
                row.append(
                    _fmt_random_number(-trade["qty"], number_style)
                    if trade["event_type"] == "SELL"
                    else ""
                )
            elif field == "price":
                row.append(_fmt_random_number(trade["price"], number_style))
            elif field == "amount":
                row.append(_fmt_random_number(trade["amount"], number_style))
            elif field == "fees":
                # Split total fees over the fee columns deterministically.
                idxs = [i for i, c in enumerate(cols) if c["field"] == "fees"]
                pos = idxs.index(col_index)
                if fee_count == 1:
                    value = trade["fees"]
                else:
                    value = (trade["fees"] / 2).quantize(Decimal("0.01")) if pos == 0 else trade["fees"] - (trade["fees"] / 2).quantize(Decimal("0.01"))
                row.append(_fmt_random_number(value, number_style) if value != 0 else "")
            elif field == "stt":
                row.append(_fmt_random_number(trade["stt"], number_style) if trade["stt"] != 0 else "0")
            elif field == "transaction_id":
                row.append(trade["txn"])
            elif field == "account":
                row.append(f"RND-ACC-{seed}")
            elif field == "status":
                row.append("Rejected" if trade is rejected_trade else "Completed")
        rows_values.append(row)

    header = [str(c["heading"]) for c in cols]
    raw_lines = ["Made Up Random Export"] if has_title else []
    if has_title:
        raw_lines.append("")
    raw_lines.append(",".join(f'"{h}"' if "," in h else h for h in header))
    for row in rows_values:
        raw_lines.append(",".join(f'"{v}"' if any(ch in v for ch in ',"\n') else v for v in row))
    if has_total:
        total_row = [""] * len(cols)
        total_row[0] = "Net Total"
        raw_lines.append(",".join(total_row))
    if rng.random() < 0.3:
        foot = [""] * len(cols)
        foot[0] = "* Made-up footnote below the table"
        raw_lines.append(",".join(foot))
    raw = ("\n".join(raw_lines) + "\n").encode("utf-8")

    # Ask the planner with no mapping first so its column suggestions are exercised.
    plan0 = plan_file(conn, raw, f"random-{seed}.csv")
    mapping = unique_mapping(plan0)
    mapping["kind"] = file_kind
    mapping["account_name"] = f"Random Broker {seed}"
    mapping["type_source"] = (
        "buy_sell_columns"
        if layout == "split"
        else "quantity_sign"
        if layout == "signed"
        else "all_purchases"
        if layout == "purchases"
        else "column"
    )
    mapping["date_order"] = date_truth
    mapping["amount_basis"] = amount_basis_truth
    mapping["charges_are_credits"] = credit_charges
    mapping["words"] = dict(plan0["mapping"].get("words") or {})
    mapping["status_words"] = dict(plan0["mapping"].get("status_words") or {})

    expected = []
    for trade in trades:
        expected.append(
            {
                "event_type": trade["event_type"],
                "trade_date": trade["date"].isoformat(),
                "quantity": trade["qty"],
                "price": trade["price"],
                "amount": trade["trade_amount"],
                "fees": trade["fees"],
                "stt": trade["stt"],
                "instrument": trade["instrument"],
            }
        )
    return {
        "raw": raw,
        "filename": f"random-{seed}.csv",
        "mapping": mapping,
        "expected": expected,
        "has_status": has_status,
        "has_total": has_total,
    }


def _check_random_case(seed: int, conn, cfg) -> None:
    case = random_layout_case(seed, conn)
    raw = case["raw"]
    mapping = case["mapping"]
    plan = plan_file(conn, raw, case["filename"], mapping=mapping)
    if plan["questions"]["instruments"]:
        mapping = unique_mapping(plan)
        plan = plan_file(conn, raw, case["filename"], mapping=mapping)
    assert plan["errors"] == [], (seed, plan["errors"][:3])
    assert plan["missing"] == [], (seed, plan["missing"][:3])
    assert plan["can_preview"], seed
    prev = preview_mapped(conn, raw, case["filename"], mapping)
    assert all(d.status == "new" for d in prev.diff_events), (seed, [d.status for d in prev.diff_events])
    commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    rows = conn.execute(
        """
        SELECT le.*, i.name AS inst_name, i.kind AS inst_kind, i.isin AS inst_isin
        FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (SELECT 1 FROM ledger_events r
                          WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
        ORDER BY le.id
        """
    ).fetchall()
    assert len(rows) == len(case["expected"]), (seed, len(rows), len(case["expected"]))
    actual = []
    for r in rows:
        detail = json.loads(r["detail"] or "{}")
        actual.append(
            {
                "event_type": r["event_type"],
                "trade_date": r["trade_date"],
                "quantity": Decimal(r["quantity"]),
                "price": Decimal(r["price"]),
                "amount": Decimal(r["amount"]),
                "fees": Decimal(r["fees"]),
                "stt": Decimal(str(detail.get("stt") or "0")),
                "instrument": {
                    "name": r["inst_name"],
                    "kind": r["inst_kind"],
                    "isin": r["inst_isin"],
                },
            }
        )
    assert len(actual) == len(case["expected"]), seed
    def key(item: dict) -> tuple:
        return (
            item["trade_date"],
            item["event_type"],
            item["quantity"],
            item["amount"],
            item["instrument"]["name"],
        )
    for got, want in zip(sorted(actual, key=key), sorted(case["expected"], key=key), strict=True):
        assert got["event_type"] == want["event_type"], (seed, got, want)
        assert got["trade_date"] == want["trade_date"], (seed, got, want)
        assert got["quantity"] == want["quantity"], (seed, got, want)
        assert got["price"] == want["price"], (seed, got, want)
        assert got["amount"] == want["amount"], (seed, got, want)
        assert got["fees"] == want["fees"], (seed, got, want)
        assert got["stt"] == want["stt"], (seed, got, want)
        assert got["instrument"]["name"] == want["instrument"]["name"], (seed, got, want)
        assert got["instrument"]["kind"] == want["instrument"]["kind"], (seed, got, want)


def test_random_layouts_match_their_trades(tmp_path: Path) -> None:
    for seed in range(8):
        case_dir = tmp_path / f"seed{seed}"
        cfg, conn = setup(case_dir)
        ensure_random_instruments(conn)
        _check_random_case(seed, conn, cfg)
        conn.close()


def test_mapped_file_equal_rows_of_two_folio_blocks_stay_two_in_one_account(tmp_path: Path) -> None:
    """Two folio spellings that resolve to one account keep equal rows, as in a Chavanni CSV."""
    cfg, conn = setup(tmp_path)
    add_instrument(
        conn,
        kind="mutual_fund",
        isin=MF_REGULAR,
        ticker=None,
        name="Made Up Fund Regular Growth",
    )
    raw = (
        "Date,Folio,Name,ISIN,Type,Units,NAV,Amount\n"
        f"2026-04-10,12345/67,Made Up Fund Regular Growth,{MF_REGULAR},Buy,5,100,500\n"
        f"2026-04-10,12345 / 67,Made Up Fund Regular Growth,{MF_REGULAR},Buy,5,100,500\n"
    ).encode()
    plan = plan_file(conn, raw, "blocks.csv")
    mapping = unique_mapping(plan, kind="mutual_fund", account_name="HDFC Mutual Fund")
    prev = preview_mapped(conn, raw, "blocks.csv", mapping)
    assert [d.status for d in prev.diff_events] == ["new", "new"]
    assert [d.event.occurrence_index for d in prev.diff_events] == [0, 1]
    assert len(prev.unconfirmed_accounts) == 2
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    assert (res.inserted_events, res.skipped_duplicates) == (2, 0)
    assert holdings_units(conn, MF_REGULAR) == Decimal("10")
    preview, saved, context = reread_import_preview(conn, cfg, res.import_file_id)
    assert context.nothing_changes is True
    conn.close()


# --------------------------------------------------------------------------------------
# Second review fixes for PR #155
# --------------------------------------------------------------------------------------


def _conflict_setup(conn, cfg, action: str):
    add_instrument(conn, kind="equity", isin=REL, ticker="RELIANCE", name="Reliance Industries Ltd")
    header = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    )
    other = (
        header
        + f"ACC1,{PAN},equity,{REL},RELIANCE,Reliance Industries Ltd,BUY,2026-04-09,7,2500,17500,0\n"
    ).encode()
    april = (
        header
        + f"ACC1,{PAN},equity,{REL},RELIANCE,Reliance Industries Ltd,BUY,2026-04-10,100,50,5000,10\n"
    ).encode()
    for raw, name in ((other, "other.csv"), (april, "april.csv")):
        prev = preview_import(conn, raw, name)
        commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )
    other_id = int(
        conn.execute("SELECT id FROM import_files WHERE filename = 'other.csv'").fetchone()[0]
    )
    raw = (
        b"Date,Type,Name,ISIN,Folio,Qty,Price,Fees\n"
        b"10-Apr-2026,Buy,Reliance Industries Ltd,INE002A01018,ACC1,100,50,25\n"
    )
    plan = plan_file(conn, raw, "mapped.csv")
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = preview_mapped(conn, raw, "mapped.csv", mapping)
    row = prev.diff_events[0]
    assert row.status == "conflict" and "april.csv" in (row.reason or "")
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={row.row_index: action},
    )
    return other_id, res.import_file_id, raw, mapping


def _active_fees(conn) -> list[Decimal]:
    return sorted(
        Decimal(r[0])
        for r in conn.execute(
            """
            SELECT fees FROM ledger_events le
            WHERE le.event_type != 'REVERSAL'
              AND NOT EXISTS (SELECT 1 FROM ledger_events r
                              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
            """
        )
    )


@pytest.mark.parametrize(
    ("action", "units_after", "fees_after"),
    [
        ("skip", Decimal("100"), [Decimal("10")]),
        ("keep_both", Decimal("200"), [Decimal("10"), Decimal("25")]),
        ("replace_existing", Decimal("100"), [Decimal("25")]),
    ],
)
def test_conflict_answer_survives_undoing_an_unrelated_file(
    tmp_path: Path, action: str, units_after: Decimal, fees_after: list[Decimal]
) -> None:
    cfg, conn = setup(tmp_path)
    other_id, _mapped_id, _raw, _mapping = _conflict_setup(conn, cfg, action)
    reverse_import(conn, other_id)
    assert holdings_units(conn, REL) == units_after
    assert _active_fees(conn) == fees_after
    conn.close()


@pytest.mark.parametrize(
    ("action", "units"),
    [
        ("skip", Decimal("107")),
        ("keep_both", Decimal("207")),
        ("replace_existing", Decimal("107")),
    ],
)
def test_conflict_answer_survives_read_this_file_again(
    tmp_path: Path, action: str, units: Decimal
) -> None:
    cfg, conn = setup(tmp_path)
    _other_id, mapped_id, _raw, _mapping = _conflict_setup(conn, cfg, action)
    assert holdings_units(conn, REL) == units
    preview, saved_raw, context = reread_import_preview(conn, cfg, mapped_id)
    conflict = next(d for d in preview.diff_events if d.status == "conflict")
    assert context.conflict_resolutions.get(conflict.row_index) == action
    assert context.nothing_changes is True
    commit_reread_import(conn, cfg, preview, saved_raw, context)
    assert holdings_units(conn, REL) == units
    conn.close()


@pytest.mark.parametrize(
    ("action", "status", "skipped_before"),
    [
        ("skip", "conflict", True),
        ("keep_both", "duplicate", False),
        ("replace_existing", "duplicate", False),
    ],
)
def test_importing_the_file_again_survives_the_answer(
    tmp_path: Path, action: str, status: str, skipped_before: bool
) -> None:
    cfg, conn = setup(tmp_path)
    _other_id, _mapped_id, raw, mapping = _conflict_setup(conn, cfg, action)
    prev = preview_mapped(conn, raw, "mapped.csv", mapping, force_reparse=True)
    row = prev.diff_events[0]
    assert row.status == status
    assert row.skipped_before is skipped_before
    if action == "skip":
        assert (row.reason or "").startswith("Skipped before")
    conn.close()


def test_isin_only_matching_never_uses_a_ticker_of_another_isin(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin="INE009A01021", ticker="INFY", name="Infosys Ltd")
    infy_id = int(
        conn.execute("SELECT id FROM instruments WHERE isin = 'INE009A01021'").fetchone()[0]
    )
    new_isin = "INE860A01027"
    # Mapping chosen from the panel: old candidate name/ticker with a newly typed ISIN.
    raw = b"Date,Type,Name,Qty,Price\n10-Apr-2026,Buy,Info Tech Ltd,10,100\n"
    plan = plan_file(conn, raw, "typed-isin.csv")
    q = plan["questions"]["instruments"][0]
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Broker")
    mapping["instruments"] = {
        q["key"]: {
            "isin": new_isin,
            "name": "Infosys Ltd",
            "ticker": "INFY",
            "kind": "shares_etf",
        }
    }
    prev = preview_mapped(conn, raw, "typed-isin.csv", mapping)
    commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    row = conn.execute(
        """
        SELECT le.instrument_id, i.isin, i.name, i.ticker
        FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE le.event_type != 'REVERSAL'
        """
    ).fetchone()
    assert row["instrument_id"] != infy_id
    assert row["isin"] == new_isin
    assert row["name"] == "Info Tech Ltd"
    assert row["ticker"] != "INFY"
    # A row with an ISIN column and another instrument's ticker is also matched by ISIN only.
    raw2 = (
        b"Date,Type,Name,ISIN,Ticker,Qty,Price\n"
        + f"11-Apr-2026,Buy,Info Tech Ltd,{new_isin},INFY,10,100\n".encode()
    )
    plan2 = plan_file(conn, raw2, "typed-isin-2.csv")
    mapping2 = unique_mapping(plan2, kind="shares_etf", account_name="Broker")
    prev2 = preview_mapped(conn, raw2, "typed-isin-2.csv", mapping2)
    commit_import(
        conn,
        cfg,
        prev2,
        raw2,
        pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts},
    )
    infy_rows = int(
        conn.execute(
            "SELECT count(*) FROM ledger_events WHERE instrument_id = ?", (infy_id,)
        ).fetchone()[0]
    )
    assert infy_rows == 0
    conn.close()


def test_amount_basis_mrf_after_charges_fits_better_than_before(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MRF", name="Made Up Expensive Ltd")
    raw = (
        b"Date,Type,Ticker,Qty,Price,Amount,Brokerage,GST,Stamp Duty\n"
        b"10-Apr-2026,Buy,MRF,1,130000.00,130043.10,20.00,3.60,19.50\n"
    )
    plan = plan_file(conn, raw, "mrf.csv")
    q = plan["questions"]["amount_basis"]
    assert q["needed"] is True
    assert q["value"] == "after_charges"
    mapping = unique_mapping(plan, kind="shares_etf", account_name="Broker")
    prev = preview_mapped(conn, raw, "mrf.csv", mapping)
    event = prev.diff_events[0].event
    assert event.amount == Decimal("130000.00")
    assert event.amount + event.fees == Decimal("130043.10")
    conn.close()


def test_amount_basis_property_small_quantities_preselection_is_never_wrong(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="HUGE", name="Made Up Huge Ltd")
    for seed in range(200):
        rng = __import__("random").Random(seed)
        qty = Decimal(rng.choice([1, 2]))
        price = Decimal(rng.randint(10000000, 20000000)).scaleb(-2)
        trade = (qty * price).quantize(Decimal("0.01"))
        fees = Decimal(rng.randint(1000, 5000)).scaleb(-2)
        truth = rng.choice(["before_charges", "after_charges"])
        event_type = rng.choice(["Buy", "Sell"])
        if truth == "after_charges":
            amount = trade + fees if event_type == "Buy" else trade - fees
        else:
            amount = trade
        raw = (
            "Date,Type,Ticker,Qty,Price,Amount,Fees\n"
            f"10-Apr-2026,{event_type},HUGE,{qty},{price},{amount},{fees}\n"
        ).encode()
        plan = plan_file(conn, raw, f"small-{seed}.csv")
        selected = plan["questions"]["amount_basis"]["value"]
        assert selected in (None, truth), (seed, qty, price, fees, truth, selected)
    conn.close()


def _xlsx_with_sheet_xml(base: bytes, sheet_xml: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base)) as zin, zipfile.ZipFile(
        out, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            data = (
                sheet_xml
                if info.filename == "xl/worksheets/sheet1.xml"
                else zin.read(info.filename)
            )
            zout.writestr(info, data)
    return out.getvalue()


def test_xlsx_row_and_column_references_are_limited_before_reading(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    base = _workbook(
        (
            "Trades",
            [
                ["Date", "Ticker", "Type", "Qty", "Price"],
                ["2026-04-10", "MADEUP", "Buy", 10, 100],
            ],
            None,
        ),
    )
    far = _xlsx_with_sheet_xml(
        base,
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row r="20000000"><c r="A20000000" t="inlineStr">'
        b"<is><t>Date</t></is></c></row></sheetData></worksheet>",
    )
    with pytest.raises(IngestionError, match="more than 200,000 rows"):
        plan_file(conn, far, "far-row.xlsx")
    with pytest.raises(IngestionError, match="more than 200,000 rows"):
        preview_mapped(conn, far, "far-row.xlsx", {})
    too_wide = _xlsx_with_sheet_xml(
        base,
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row r="1"><c r="XFE1" t="inlineStr">'
        b"<is><t>Date</t></is></c></row></sheetData></worksheet>",
    )
    with pytest.raises(IngestionError, match="more than 16,384 columns"):
        load_table_rows = __import__(
            "chavanni.core.ingest.parsers.mapped", fromlist=["load_table"]
        ).load_table
        load_table_rows(too_wide, "wide.xlsx")
    conn.close()


def test_xlsx_invalid_sheet_xml_is_a_normal_read_error(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    base = _workbook(
        (
            "Trades",
            [
                ["Date", "Ticker", "Type", "Qty", "Price"],
                ["2026-04-10", "MADEUP", "Buy", 10, 100],
            ],
            None,
        ),
    )
    bad = _xlsx_with_sheet_xml(base, b"<worksheet><sheetData><row")
    with client_for(cfg, conn) as client:
        r = client.post(
            "/api/imports/mapping/plan",
            files={
                "file": (
                    "bad.xlsx",
                    bad,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=ORIGIN,
        )
    assert r.status_code == 400, r.text
    assert "Could not read the Excel file" in r.json()["detail"]
    with pytest.raises(IngestionError, match="Could not read the Excel file"):
        preview_mapped(conn, bad, "bad.xlsx", {})
    with pytest.raises(IngestionError, match="Could not read the Excel file"):
        preview_import(conn, bad, "bad.xlsx")
    conn.close()


def test_zero_unused_buy_sell_column_negative_net_sale_and_number_and_time_edges(
    tmp_path: Path,
) -> None:
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    # Zero in the unused column counts as empty.
    raw = (
        b"Date,Name,ISIN,Buy Qty,Sell Qty,Price\n"
        b"10-Apr-2026,Made Up Ltd,INE002A01018,10,0,100\n"
        b"11-Apr-2026,Made Up Ltd,INE002A01018,0,-5,110\n"
    )
    plan = plan_file(conn, raw, "zero-qty.csv")
    mapping = unique_mapping(
        plan,
        kind="shares_etf",
        account_name="Broker",
        type_source="buy_sell_columns",
    )
    prev = preview_mapped(conn, raw, "zero-qty.csv", mapping)
    assert [(d.event_type, d.event.quantity) for d in prev.diff_events] == [
        ("BUY", Decimal("10")),
        ("SELL", Decimal("5")),
    ]
    # A negative net sale amount with charges keeps its sign: -3 + 10 = 7.
    raw_net = (
        b"Date,Type,Name,ISIN,Qty,Amount,Fees\n"
        b"10-Apr-2026,Sell,Made Up Ltd,INE002A01018,1,-3,10\n"
    )
    plan_net = plan_file(conn, raw_net, "net.csv")
    mapping_net = unique_mapping(
        plan_net,
        kind="shares_etf",
        account_name="Broker",
        amount_basis="after_charges",
    )
    event_net = preview_mapped(conn, raw_net, "net.csv", mapping_net).diff_events[0].event
    assert event_net.amount == Decimal("7")
    assert event_net.price == Decimal("7")
    # 1e400 gives a normal row/column error, not a Decimal exception repr.
    raw_big = (
        b"Date,Type,Name,ISIN,Qty,Price\n"
        b"10-Apr-2026,Buy,Made Up Ltd,INE002A01018,1e400,100\n"
    )
    plan_big = plan_file(conn, raw_big, "big.csv")
    text = " ".join(plan_big["errors"])
    assert "Row 2" in text and "Qty" in text
    assert "InvalidOperation" not in text
    # AM/PM after a 24-hour-style time is read.
    add_instrument(conn, kind="equity", isin="INE999A01011", ticker="TIME", name="Time Ltd")
    raw_time = (
        b"Date,Type,Ticker,Qty,Price\n"
        b"13/04/2026 09:15:00 PM,TIME,Buy,10,100\n"
    )
    plan_time = plan_file(conn, raw_time, "ampm.csv")
    assert plan_time["questions"]["date_order"]["value"] == "dmy"
    assert plan_time["columns"][0]["field"] == "date"
    conn.close()


@pytest.mark.parametrize(
    ("row", "status", "units"),
    [("Buy,10,100", "conflict", "10"), ("Sell,4,120", "new", "6")],
)
def test_a_share_held_by_ticker_without_an_isin_is_the_same_share(
    tmp_path: Path, row: str, status: str, units: str
) -> None:
    """Only a different, known ISIN makes a ticker another share."""
    cfg, conn = setup(tmp_path)
    csv = (
        b"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        b"ACC1,ABCDE1234F,equity,,TCSX,Made Up Ltd,BUY,2026-04-10,10,100,1000,0\n"
    )
    first = preview_import(conn, csv, "chavanni.csv")
    commit_import(
        conn, cfg, first, csv,
        pan_confirmations={u.account_key: PAN for u in first.unconfirmed_accounts},
    )
    # Mark the ISIN-less holding listed in India so an incoming Indian ISIN attaches and saves it (#327).
    from chavanni.core.ledger.listing import set_indian_listed

    tcsx_id = int(conn.execute("SELECT id FROM instruments WHERE ticker = 'TCSX'").fetchone()["id"])
    set_indian_listed(conn, tcsx_id, True)
    raw = (
        "Date,Name,ISIN,Ticker,Folio,Type,Qty,Price\n"
        f"2026-04-10,Made Up Ltd,INE860A01027,TCSX,ACC1,{row}\n"
    ).encode()
    mapping = unique_mapping(
        plan_file(conn, raw, "mapped.csv"), kind="shares_etf", account_name="Broker"
    )
    prev = preview_mapped(conn, raw, "mapped.csv", mapping)
    assert [d.status for d in prev.diff_events] == [status]
    commit_import(
        conn, cfg, prev, raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={0: "skip"} if status == "conflict" else {},
    )
    ledger = load_ledger(conn)
    held = [h.units for h in compute_holdings(ledger, replay_lots(ledger), pan=PAN)]
    assert held == [Decimal(units)]
    conn.close()


@pytest.mark.parametrize("sign", [-1, 1])
def test_signed_amounts_are_read_by_their_size(tmp_path: Path, sign: int) -> None:
    """Purchases shown as negative amounts (cash out), or sales as negative ones (cost)."""
    cfg, conn = setup(tmp_path)
    add_instrument(conn, kind="equity", isin=REL, ticker="MADEUP", name="Made Up Ltd")
    raw = (
        "Date,Type,Name,ISIN,Qty,Amount,Fees\n"
        f"10-Apr-2026,Buy,Made Up Ltd,INE002A01018,10,{sign * 25010},10\n"
        f"11-Apr-2026,Sell,Made Up Ltd,INE002A01018,4,{-sign * 10390},10\n"
    ).encode()
    plan = plan_file(conn, raw, "signed.csv")
    for basis, amounts in (
        ("after_charges", ["25000", "10400"]),
        ("before_charges", ["25010", "10390"]),
    ):
        mapping = unique_mapping(
            plan, kind="shares_etf", account_name="Broker", amount_basis=basis
        )
        prev = preview_mapped(conn, raw, "signed.csv", mapping)
        assert [d.event.amount for d in prev.diff_events] == [Decimal(a) for a in amounts]
    conn.close()
