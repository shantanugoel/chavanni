"""Issue #15: reject impossible entries and show sales with no matching purchase.

All PANs, names, accounts and statements here are made up.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.pans import pan_ids
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
FY = "2026-27"
TODAY = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # 11:30 IST
ORIGIN = {"Origin": "https://localhost"}
HEADER = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: TODAY)


@pytest.fixture
def env(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    with client:
        yield cfg, conn, client
    conn.close()


def _manual(client: TestClient, **overrides: object):
    body: dict[str, object] = {
        "pan": PAN,
        "account_institution": "Manual",
        "account_external_id": "MANUAL-1",
        "kind": "equity",
        "isin": "INE009A01021",
        "ticker": "INFY",
        "name": "Infosys Ltd",
        "event_type": "BUY",
        "trade_date": "2026-01-10",
        "quantity": "10",
        "price": "100",
        "amount": "1000.00",
        "fees": "0",
    }
    body.update(overrides)
    return client.post("/api/manual-events", json=body, headers=ORIGIN)


def _add_manual(client: TestClient, **overrides: object) -> int:
    r = _manual(client, **overrides)
    assert r.status_code == 200, r.text
    return int(r.json()["event_id"])


def _csv(*rows: str) -> bytes:
    return (HEADER + "".join(rows)).encode()


def _import_csv(cfg: Config, conn: sqlite3.Connection, raw: bytes, name: str = "entries.csv"):
    prev = preview_import(conn, raw, name)
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )


def _pid(conn: sqlite3.Connection) -> str:
    return pan_ids(conn)[PAN]


def _event_rows(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0])


def _mcp(cfg: Config, tool: str, args: dict[str, Any]) -> Any:
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    return sc.get("result", sc)


# --------------------------------------------------------------------------------------
# Done when: API tests cover each rejection
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"trade_date": "2026-12-11"}, "after today"),
        ({"trade_date": "10-01-2026"}, "YYYY-MM-DD"),
        ({"quantity": "0"}, "greater than zero"),
        ({"quantity": "-5"}, "negative"),
        ({"quantity": "1e2"}, "plain decimal"),
        ({"quantity": "1_000"}, "underscores"),
        ({"quantity": "१२३"}, "ASCII"),
        ({"price": "1,000"}, "without commas"),
        ({"amount": "NaN"}, "finite"),
        ({"quantity": "10", "price": "100", "amount": "900"}, "match quantity"),
        ({"event_type": "OPENING_LOT", "quantity": "0"}, "greater than zero"),
    ],
)
def test_manual_add_rejects_impossible_entries(env, overrides: dict[str, object], needle: str) -> None:
    _cfg, conn, client = env
    before = _event_rows(conn)
    r = _manual(client, **overrides)
    assert r.status_code == 400, (overrides, r.status_code, r.text)
    assert needle.lower() in r.json()["detail"].lower(), (overrides, r.json()["detail"])
    assert _event_rows(conn) == before


def test_manual_add_requires_after_today_ist_and_qty_where_needed(env) -> None:
    _cfg, conn, client = env
    # DIVIDEND is an amount-only event: zero quantity is fine.
    r = _manual(
        client,
        event_type="DIVIDEND",
        quantity="0",
        price="0",
        amount="500.00",
        trade_date="2026-12-10",
    )
    assert r.status_code == 200, r.text
    # OPENING_LOT is unit-based: zero is refused with a message telling what to fix.
    r = _manual(client, event_type="OPENING_LOT", quantity="0.00")
    assert r.status_code == 400, r.text
    assert "greater than zero" in r.json()["detail"]
    assert _event_rows(conn) == 1  # only the accepted dividend event


def test_event_edit_rejects_zero_quantity_where_a_quantity_is_needed(env) -> None:
    _cfg, _conn, client = env
    opening = _add_manual(client, event_type="OPENING_LOT", quantity="10", price="100", amount="1000")
    r = client.patch(f"/api/events/{opening}", json={"quantity": "0"}, headers=ORIGIN)
    assert r.status_code == 400, r.text
    assert "greater than zero" in r.json()["detail"]

    dividend = _add_manual(
        client,
        event_type="DIVIDEND",
        quantity="0",
        price="0",
        amount="250.00",
        trade_date="2026-02-01",
    )
    r = client.patch(f"/api/events/{dividend}", json={"amount": "300.00"}, headers=ORIGIN)
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------------------
# Done when: CSV rejections at preview name the row and what to fix
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "needle"),
    [
        ("A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-12-11,1,100,100,0\n", "after today"),
        ("A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-06-01,0,100,0,0\n", "greater than zero"),
        ("A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-06-01,1e2,100,10000,0\n", "plain decimal"),
        ('A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-06-01,"1,000",100,100000,0\n', "without commas"),
        ("A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-06-01,10,100,900,0\n", "match quantity"),
    ],
)
def test_chavanni_csv_rejects_bad_row_at_preview(
    env, row: str, needle: str, tmp_path: Path
) -> None:
    cfg, conn, client = env
    raw = _csv(
        "A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-06-01,10,100,1000,0\n",
        row,
    )
    with pytest.raises(IngestionError) as exc:
        parse_chavanni_csv(raw)
    msg = str(exc.value)
    assert "row 3" in msg.lower(), msg
    assert needle in msg.lower(), msg

    r = client.post(
        "/api/imports/preview",
        files={"file": ("bad.csv", raw, "text/csv")},
        headers=ORIGIN,
    )
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "row 3" in detail.lower() and needle in detail.lower(), detail
    # Preview left nothing behind.
    assert _event_rows(conn) == 0
    assert conn.execute("SELECT count(*) FROM import_files").fetchone()[0] == 0


def test_chavanni_csv_accepts_valid_rows_at_the_tolerance(env) -> None:
    cfg, conn, _client = env
    raw = _csv(
        # quantity x price = 1000.04, within 1000 x 0.00005 + 1.00004 x 0.0005 + 0.01.
        "A1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys,BUY,2026-06-01,1000.0000,1.00004,1000.04,0\n"
    )
    res = _import_csv(cfg, conn, raw)
    assert res.inserted_events == 1


# --------------------------------------------------------------------------------------
# Done when: refused and confirmed oversell, and back-dated entries making a later sale short
# --------------------------------------------------------------------------------------


def _shortfalls(r) -> list[dict[str, object]]:
    body = r.json()
    detail = body["detail"]
    assert isinstance(detail, dict), body
    assert detail["message"]
    return detail["shortfalls"]


def test_manual_oversell_refused_then_confirmed_and_stored_as_entered(env) -> None:
    _cfg, conn, client = env
    r = _manual(client, event_type="SELL", quantity="5", price="120", amount="600")
    assert r.status_code == 409, r.text
    (short,) = _shortfalls(r)
    assert short["instrument_name"] == "Infosys Ltd"
    assert short["account_label"] == "Manual · MANUAL-1"
    assert short["trade_date"] == "2026-01-10"
    assert Decimal(str(short["units_short"])) == Decimal("5")
    assert "confirm" in r.json()["detail"]["message"].lower()
    assert _event_rows(conn) == 0

    r = _manual(
        client,
        event_type="SELL",
        quantity="5",
        price="120",
        amount="600",
        confirm_shortfall=True,
    )
    assert r.status_code == 200, r.text
    ev = conn.execute("SELECT quantity, event_type FROM ledger_events WHERE id = ?", (r.json()["event_id"],)).fetchone()
    assert ev["quantity"] == "5" and ev["event_type"] == "SELL"

    # A later purchase does not hide the confirmed shortfall: the tax year is still incomplete.
    g = client.get(f"/api/gains?fy=2025-26&pan_id={_pid(conn)}").json()
    assert g["totals_complete"] is False
    assert g["excluded_sales_count"] == 1
    assert g["incomplete_rows"][0]["status"] == "needs_earlier_purchase"


def test_manual_sell_within_holding_needs_no_confirmation(env) -> None:
    _cfg, _conn, client = env
    _add_manual(client, event_type="BUY", quantity="10", price="100", amount="1000")
    r = _manual(client, event_type="SELL", quantity="10", price="120", amount="1200")
    assert r.status_code == 200, r.text


def test_edit_sell_quantity_over_holding_needs_confirmation(env) -> None:
    _cfg, conn, client = env
    _add_manual(client, event_type="BUY", quantity="10", price="100", amount="1000")
    sell = _add_manual(
        client, event_type="SELL", quantity="8", price="120", amount="960", trade_date="2026-03-01"
    )
    before = _event_rows(conn)
    r = client.patch(f"/api/events/{sell}", json={"quantity": "15"}, headers=ORIGIN)
    assert r.status_code == 409, r.text
    (short,) = _shortfalls(r)
    assert short["trade_date"] == "2026-03-01"
    assert Decimal(str(short["units_short"])) == Decimal("5")
    assert _event_rows(conn) == before

    r = client.patch(
        f"/api/events/{sell}",
        json={"quantity": "15", "confirm_shortfall": True},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    assert Decimal(r.json()["quantity"]) == Decimal("15")
    assert _event_rows(conn) == before + 2


def test_backdated_buy_edit_making_later_sale_short_is_refused_then_confirmed(env) -> None:
    _cfg, conn, client = env
    buy = _add_manual(client, event_type="BUY", quantity="10", price="100", amount="1000", trade_date="2026-01-10")
    _add_manual(client, event_type="SELL", quantity="10", price="120", amount="1200", trade_date="2026-03-10")
    before = _event_rows(conn)

    # Move the buy after the sale: the existing sale is now short by 10 units.
    r = client.patch(f"/api/events/{buy}", json={"trade_date": "2026-04-10"}, headers=ORIGIN)
    assert r.status_code == 409, r.text
    (short,) = _shortfalls(r)
    assert short["trade_date"] == "2026-03-10"
    assert Decimal(str(short["units_short"])) == Decimal("10")
    assert _event_rows(conn) == before
    assert conn.execute("SELECT trade_date FROM ledger_events WHERE id = ?", (buy,)).fetchone()[0] == "2026-01-10"

    r = client.patch(
        f"/api/events/{buy}",
        json={"trade_date": "2026-04-10", "confirm_shortfall": True},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    assert _event_rows(conn) == before + 2
    g = client.get(f"/api/gains?fy=2025-26&pan_id={_pid(conn)}").json()
    assert g["totals_complete"] is False
    assert any(r["status"] == "needs_earlier_purchase" for r in g["incomplete_rows"])


def test_backdated_sell_insert_making_later_sale_short_is_refused_then_confirmed(env) -> None:
    _cfg, conn, client = env
    _add_manual(client, event_type="BUY", quantity="10", price="100", amount="1000", trade_date="2026-01-10")
    _add_manual(client, event_type="SELL", quantity="10", price="120", amount="1200", trade_date="2026-03-10")
    before = _event_rows(conn)

    r = _manual(
        client,
        event_type="SELL",
        quantity="5",
        price="110",
        amount="550",
        trade_date="2026-02-10",
    )
    assert r.status_code == 409, r.text
    (short,) = _shortfalls(r)
    assert short["trade_date"] == "2026-03-10"
    assert Decimal(str(short["units_short"])) == Decimal("5")
    assert _event_rows(conn) == before

    r = _manual(
        client,
        event_type="SELL",
        quantity="5",
        price="110",
        amount="550",
        trade_date="2026-02-10",
        confirm_shortfall=True,
    )
    assert r.status_code == 200, r.text
    assert _event_rows(conn) == before + 1


def test_reducing_buy_quantity_making_later_sale_short_is_refused(env) -> None:
    _cfg, conn, client = env
    buy = _add_manual(client, event_type="BUY", quantity="10", price="100", amount="1000", trade_date="2026-01-10")
    _add_manual(client, event_type="SELL", quantity="10", price="120", amount="1200", trade_date="2026-03-10")
    before = _event_rows(conn)
    r = client.patch(f"/api/events/{buy}", json={"quantity": "5"}, headers=ORIGIN)
    assert r.status_code == 409, r.text
    (short,) = _shortfalls(r)
    assert short["trade_date"] == "2026-03-10"
    assert Decimal(str(short["units_short"])) == Decimal("5")
    assert _event_rows(conn) == before


# --------------------------------------------------------------------------------------
# Done when: import with a missing purchase shows unmatched units on Tax and MCP
# --------------------------------------------------------------------------------------


def test_missing_purchase_import_shows_unmatched_units_on_tax_and_mcp(env) -> None:
    cfg, conn, client = env
    raw = _csv(
        "CDSL-1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys Ltd,SELL,2026-06-10,5,120.00,600.00,0\n",
        "CDSL-1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys Ltd,BUY,2026-07-01,2,130.00,260.00,0\n",
    )
    res = _import_csv(cfg, conn, raw)
    assert res.inserted_events == 2

    g = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
    assert g["totals_complete"] is False
    assert g["excluded_sales_count"] == 1
    assert g["ltcg_112a_headroom"] is None
    assert g["stcg_111a_gain"] == "0.00" and g["ltcg_112a_gain"] == "0.00"
    assert g["rows"] == []
    (ir,) = g["incomplete_rows"]
    assert ir["status"] == "needs_earlier_purchase"
    assert ir["instrument_name"] == "Infosys Ltd"
    assert ir["account_label"] == "Broker · CDSL-1"
    assert ir["sell_date"] == "2026-06-10"
    assert Decimal(ir["units"]) == Decimal("5")
    assert ir["actual_cost"] is None
    assert ir["event_id"] is None and ir["lot_id"] is None
    assert "unmatched_disposal" in ir["quality_reasons"]
    assert "no earlier purchase on record" in (ir["quality_note"] or "").lower()
    assert "earlier statement may be missing" in (ir["quality_note"] or "").lower()

    harvest = client.get(f"/api/gains/harvest?fy={FY}&pan_id={_pid(conn)}").json()
    assert harvest["totals_complete"] is False
    assert harvest["excluded_sales_count"] == 1
    assert harvest["ltcg_112a_headroom"] is None

    notes = client.get(f"/api/overview?pan_id={_pid(conn)}").json()["risk_notes"]
    assert any(n["note_key"].startswith("tax:headroom_unknown:") for n in notes)

    # MCP get_realized_gains carries the same unmatched sale, not counted as a zero-cost gain.
    mg = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": FY, "include_rows": True})
    assert mg["totals_complete"] is False and mg["ltcg_112a_headroom"] is None
    assert "headroom_note" in mg
    assert mg["excluded_sales_count"] == 1
    assert mg["stcg_111a_gain"] == "0.00" and mg["ltcg_112a_gain"] == "0.00"
    (mir,) = mg["incomplete_rows"]
    assert mir["status"] == "needs_earlier_purchase"
    assert mir["instrument_name"] == "Infosys Ltd"
    assert mir["account_label"] == "Broker · CDSL-1"
    assert mir["sell_date"] == "2026-06-10"
    assert Decimal(mir["units"]) == Decimal("5")
    assert "no earlier purchase on record" in (mir["note"] or "").lower()

    mh = _mcp(cfg, "get_tax_harvesting", {"pan": PAN, "fy": FY})
    assert mh["totals_complete"] is False and mh["ltcg_112a_headroom"] is None
    assert mh["gain_candidates"] == []

    # Schedule 112A CSV lists it with a status and no gain.
    csv_r = client.get(f"/api/gains/schedule-112a.csv?fy={FY}&pan_id={_pid(conn)}")
    assert csv_r.status_code == 200
    assert csv_r.headers["X-Chavanni-Excluded-Sales"] == "1"
    assert "Needs earlier purchase" in csv_r.text


def test_unmatched_non_taxable_transfer_does_not_mark_tax_incomplete(env) -> None:
    cfg, conn, client = env
    raw = _csv(
        "CDSL-1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys Ltd,TRANSFER_OUT,2026-06-10,5,0,0,0\n"
    )
    _import_csv(cfg, conn, raw)
    g = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
    assert g["totals_complete"] is True
    assert g["excluded_sales_count"] == 0
    assert g["incomplete_rows"] == []
    assert g["ltcg_112a_headroom"] is not None


def test_holding_shows_unmatched_sale_units_and_cause(env) -> None:
    cfg, conn, client = env
    raw = _csv(
        "CDSL-1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys Ltd,SELL,2026-06-10,5,120.00,600.00,0\n",
        "CDSL-1,QQQQQ1111Q,equity,INE009A01021,INFY,Infosys Ltd,BUY,2026-07-01,2,130.00,260.00,0\n",
    )
    _import_csv(cfg, conn, raw)
    inst_id = int(
        conn.execute("SELECT id FROM instruments WHERE isin = 'INE009A01021'").fetchone()["id"]
    )
    hs = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()
    h = next(x for x in hs if x["instrument_id"] == inst_id)
    (unmatched,) = h["unmatched_sales"]
    assert unmatched["event_id"] > 0
    assert unmatched["instrument_name"] == "Infosys Ltd"
    assert unmatched["account_label"] == "Broker · CDSL-1"
    assert unmatched["sell_date"] == "2026-06-10"
    assert Decimal(unmatched["units"]) == Decimal("5")
    assert "no earlier purchase on record" in unmatched["cause"].lower()

    det = client.get(f"/api/holdings/{inst_id}?pan_id={_pid(conn)}").json()
    assert det["holding"]["unmatched_sales"] == h["unmatched_sales"]

    mcp_h = _mcp(cfg, "get_holdings", {"pan": PAN})
    m = next(x for x in mcp_h if x["isin"] == "INE009A01021")
    assert len(m["unmatched_sales"]) == 1
    assert Decimal(m["unmatched_sales"][0]["units"]) == Decimal("5")
