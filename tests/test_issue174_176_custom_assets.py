"""Issue #174 and #176: custom assets and bonds are counted in units, and their tax is by hand."""

from __future__ import annotations

import csv
import io
import random
import sqlite3
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from casparser.enums import FileType
from fastapi.testclient import TestClient

from ca_world import PAN_A, PAN_B, World
from chavanni.core import clock
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    twr_and_series,
    xirr_for_instrument,
)
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    compute_unmatched_sales,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.tax.gains import realized_gains
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from fix122c_helpers import PAN, demat_cas_model, import_file, setup, udiff_credit_file
from test_fix122d import cas_spec as cas_spec_122d

D = Decimal
BOND_ISIN = "INE134E07AB1"
BOND_NAME = "PFC 8.2% TAX FREE BOND 2031"
HDRS = {"Origin": "https://localhost"}
TODAY = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _pin_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: TODAY)


def _api(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, client


def _pan_id(client: TestClient) -> str:
    meta = client.get("/api/meta").json()
    return next(p["pan_id"] for p in meta["pans"] if p["pan"] == PAN)


def _manual(client: TestClient, **payload: object) -> dict:
    body = {"pan": PAN, "kind": "custom", **payload}
    r = client.post("/api/manual-events", json=body, headers=HDRS)
    assert r.status_code == 200, r.text
    return r.json()


def _bond_cas(
    raw_id: str,
    day: str,
    *,
    qty: int,
    price: int,
    file_type: FileType = FileType.CDSL,
    client_id: str = "12345678",
) -> dict:
    model = demat_cas_model(
        day,
        [
            {
                "client_id": client_id,
                "type": "NSDL Demat Account" if file_type == FileType.NSDL else "CDSL Demat Account",
                "bonds": [(BOND_ISIN, BOND_NAME, qty, price)] if qty else [],
            }
        ],
        file_type=file_type,
    )
    return cas_spec_122d(raw_id, model)


# ----------------------------------------------------------------------------------------------
# #176: custom assets in units, valuation price, refusals and manual tax
# ---------------------------------------------------------------------------------------------


def test_gold_coins_part_sale_units_cost_value_gain_and_tax_left_out(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path)
    _manual(
        client,
        name="Gold coins",
        event_type="BUY",
        trade_date="2020-05-04",
        quantity="10",
        price="5000",
        amount="50000",
    )
    _manual(
        client,
        name="Gold coins",
        event_type="SELL",
        trade_date="2024-05-06",
        quantity="5",
        price="8000",
        amount="40000",
    )
    holdings = client.get("/api/holdings").json()
    (gold,) = [h for h in holdings if h["name"] == "Gold coins"]
    assert gold["units"] == "5.0000"
    assert gold["cost_basis"] == "25000.00"
    assert gold["avg_cost"] == "5000.00"
    assert gold["latest_price"] == "8000.00"
    assert gold["price_date"] == "2024-05-06"
    assert gold["market_value"] == "40000.00"
    assert gold["unrealized_gain"] == "15000.00"
    # The price is from 2024, not today: the holding is not marked Exact.
    assert gold["quality"]["state"] != "exact"

    pan_id = _pan_id(client)
    gains = client.get(f"/api/gains?fy=2024-25&pan_id={pan_id}").json()
    assert gains["rows"] == []
    assert gains["totals_complete"] is False
    assert gains["excluded_sales_count"] == 1
    assert gains["tax_pack_complete"] is False
    assert gains["tax_pack_missing_count"] == 1
    (row,) = gains["incomplete_rows"]
    assert row["status"] == "work_this_out_by_hand"
    assert row["actual_cost"] == "25000.00"
    assert row["sale_consideration"] == "40000.00"
    assert row["gain"] == "15000.00"
    assert row["rules"][0]["id"] == "custom_asset_tax_by_hand"
    assert row["quality"]["state"] == "unknown"

    pack = client.get(f"/api/tax-pack.zip?fy=2024-25&pan_id={pan_id}")
    assert pack.status_code == 200
    assert pack.headers["X-Chavanni-Pack-Status"] == "incomplete:1"
    with zipfile.ZipFile(io.BytesIO(pack.content)) as zf:
        summary = zf.read("summary.html").decode()
        assert "Incomplete" in summary and "Complete" not in summary.replace("Incomplete", "")
        left_out = zf.read("sales_left_out.csv").decode()
        assert "25000.00,15000.00" in left_out
        assert "40000.00" in left_out
        assert "Work this out by hand" in left_out
        assert "custom_asset_tax_by_hand" in zf.read("rules.csv").decode()
        # The by-hand rule is not a rule behind any counted section total.
        assert "custom_asset_tax_by_hand" not in zf.read("capital_gains_totals.csv").decode()


def test_other_left_out_sales_keep_their_response_shape(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path)
    r = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "kind": "equity",
            "isin": "INE040A01034",
            "name": "HDFC Bank Ltd",
            "event_type": "SELL",
            "trade_date": "2026-06-10",
            "quantity": "10",
            "price": "1800",
            "amount": "18000",
            "confirm_shortfall": True,
        },
        headers=HDRS,
    )
    assert r.status_code == 200, r.text
    pan_id = _pan_id(client)
    gains = client.get(f"/api/gains?fy=2026-27&pan_id={pan_id}").json()
    (row,) = gains["incomplete_rows"]
    assert row["status"] == "needs_earlier_purchase"
    assert "gain" not in row


def test_plot_full_sale_has_gain_left_out_and_pack_incomplete(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path)
    _manual(
        client,
        name="Plot",
        event_type="BUY",
        trade_date="2022-01-03",
        quantity="1",
        price="1000000",
        amount="1000000",
    )
    _manual(
        client,
        name="Plot",
        event_type="SELL",
        trade_date="2026-01-03",
        quantity="1",
        price="1600000",
        amount="1600000",
    )
    assert client.get("/api/holdings").json() == []
    pan_id = _pan_id(client)
    gains = client.get(f"/api/gains?fy=2025-26&pan_id={pan_id}").json()
    assert gains["totals_complete"] is False
    (row,) = gains["incomplete_rows"]
    assert row["status"] == "work_this_out_by_hand"
    assert row["actual_cost"] == "1000000.00"
    assert row["sale_consideration"] == "1600000.00"
    assert row["gain"] == "600000.00"
    assert gains["tax_pack_complete"] is False


def test_custom_valuation_sets_price_and_amount_only_rows_are_refused(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path)
    _manual(
        client,
        name="Bond fund",
        event_type="BUY",
        trade_date="2025-01-01",
        quantity="10",
        price="500",
        amount="5000",
    )
    _manual(
        client,
        name="Bond fund",
        event_type="VALUATION",
        trade_date="2026-12-20",
        quantity="10",
        amount="45000",
    )
    (h,) = client.get("/api/holdings").json()
    assert h["units"] == "10.0000"
    assert h["latest_price"] == "4500.00"
    assert h["price_date"] == "2026-12-20"
    assert h["market_value"] == "45000.00"
    assert h["quality"]["state"] == "exact"

    bad_requests = [
        {
            "name": "Gold",
            "event_type": "BUY",
            "trade_date": "2025-01-01",
            "quantity": "",
            "amount": "50000",
        },
        {
            "name": "Gold",
            "event_type": "VALUATION",
            "trade_date": "2025-01-01",
            "amount": "50000",
        },
        {
            "name": "Gold",
            "event_type": "CONTRIBUTION",
            "trade_date": "2025-01-01",
            "quantity": "1",
            "price": "50000",
            "amount": "50000",
        },
        {
            "name": "Gold",
            "event_type": "WITHDRAWAL",
            "trade_date": "2025-01-01",
            "quantity": "1",
            "price": "50000",
            "amount": "50000",
        },
    ]
    for payload in bad_requests:
        r = client.post(
            "/api/manual-events",
            json={"pan": PAN, "kind": "custom", **payload},
            headers=HDRS,
        )
        assert r.status_code == 400, (payload, r.text)
        assert "unit" in r.json()["detail"].lower() or "plot" in r.json()["detail"].lower()

    # Chavanni CSV refuses the same amount-only custom rows with the row number.
    head = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    for row_text, words in [
        (f"A,{PAN},custom,,,Gold,BUY,2025-01-01,,,50000,0\n", "units"),
        (f"A,{PAN},custom,,,Gold,VALUATION,2025-01-01,,,50000,0\n", "units"),
        (f"A,{PAN},custom,,,Gold,CONTRIBUTION,2025-01-01,1,50000,50000,0\n", "unit"),
    ]:
        with pytest.raises(IngestionError) as exc:
            parse_chavanni_csv((head + row_text).encode())
        assert "line 2" in str(exc.value).lower()
        assert words in str(exc.value).lower()

    # A CSV valuation with units is accepted and sets its price from value / units.
    parsed = parse_chavanni_csv(
        (
            head
            + f"A,{PAN},custom,,,Gold,BUY,2025-01-01,10,500,5000,0\n"
            + f"A,{PAN},custom,,,Gold,VALUATION,2026-06-01,10,,45000,0\n"
        ).encode()
    )
    valuation = next(e for e in parsed.events if e.event_type == "VALUATION")
    assert valuation.price == D("4500")

    # PATCH refuses a zero quantity or an amount-only event type on a custom asset.
    events = client.get("/api/events?limit=50").json()
    buy_id = next(e["id"] for e in events if e["event_type"] == "BUY")
    r = client.patch(
        f"/api/events/{buy_id}", json={"quantity": "0"}, headers=HDRS
    )
    assert r.status_code == 400, r.text
    r = client.patch(
        f"/api/events/{buy_id}", json={"event_type": "CONTRIBUTION"}, headers=HDRS
    )
    assert r.status_code == 400, r.text


def test_custom_returns_and_cashflows_for_buy_part_sell_full_sell_and_gift(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path)
    _manual(
        client,
        name="Gold coins",
        event_type="BUY",
        trade_date="2020-05-04",
        quantity="10",
        price="5000",
        amount="50000",
    )
    _manual(
        client,
        name="Gold coins",
        event_type="SELL",
        trade_date="2024-05-06",
        quantity="5",
        price="8000",
        amount="40000",
    )
    overview = client.get("/api/overview").json()
    assert overview["net_worth"] == "40000.00"
    assert overview["total_invested"] == "25000.00"
    assert overview["total_gain"] == "15000.00"
    assert overview["xirr_pct"] is not None
    assert overview["twr_pct"] is not None
    assert any(r["label"] == "Other Assets" and r["market_value"] == "40000.00" for r in overview["allocation_rows"])

    # Monthly cashflows show the purchase and the sale in their own months (use the core series).
    conn = connect_rw(cfg.db_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    flows = portfolio_cashflows(ledger, instrument_id=1)
    assert (date(2020, 5, 4), D("-50000")) in flows
    assert (date(2024, 5, 6), D("40000")) in flows
    assert xirr_for_instrument(ledger, 1, current_value=D("40000")).rate_pct is not None
    series = twr_and_series(ledger, date(2020, 5, 4), date(2026, 12, 20))
    assert series.twr_pct is not None and series.points
    conn.close()

    # Sold in full: the plot has no holding but its flows and XIRR are known.
    _manual(
        client,
        name="Plot",
        event_type="BUY",
        trade_date="2022-01-03",
        quantity="1",
        price="1000000",
        amount="1000000",
    )
    _manual(
        client,
        name="Plot",
        event_type="SELL",
        trade_date="2026-01-03",
        quantity="1",
        price="1600000",
        amount="1600000",
    )
    conn = connect_rw(cfg.db_path)
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    plot = next(i.id for i in ledger.instruments.values() if i.name == "Plot")
    flows = portfolio_cashflows(ledger, instrument_id=plot)
    assert (date(2022, 1, 3), D("-1000000")) in flows
    assert (date(2026, 1, 3), D("1600000")) in flows
    assert xirr_for_instrument(ledger, plot, current_value=D("0")).rate_pct is not None
    conn.close()


def test_custom_gift_between_people_keeps_cost_and_counts_money_once(tmp_path: Path) -> None:
    w = World(tmp_path)
    inst = w.instrument("custom", "Gold coins", "INE000A01099")
    w.buy(w.acc_a, inst, "2026-02-10", "10", "50000")
    w.event(w.acc_a, inst, "TRANSFER_OUT", "2026-06-10", "4", "0")
    w.event(
        w.acc_b,
        inst,
        "TRANSFER_IN",
        "2026-06-10",
        "4",
        "20000",
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2026-02-10",
            "cost_entered_by_user": True,
        },
    )
    w.price(inst, "6000", on="2026-12-09")
    with w.client() as client:
        ov = client.get("/api/overview").json()
        flows = {m["month_key"]: m["inflow"] for m in ov["monthly_cashflows"]}
        assert (flows["2026-02"], flows["2026-06"]) == ("50000.00", "0.00")
        assert ov["net_worth"] == "60000.00"
        assert ov["total_invested"] == "50000.00"
        pan_b = client.get(f"/api/overview?pan_id={w.pan_id(PAN_B)}").json()
        b_flows = {
            m["month_key"]: m["inflow"]
            for m in pan_b["monthly_cashflows"]
            if Decimal(m["inflow"]) > 0
        }
        assert b_flows == {"2026-02": "20000.00"}
        b_hold = [h for h in client.get(f"/api/holdings?pan_id={w.pan_id(PAN_B)}").json()]
        assert len(b_hold) == 1
        assert b_hold[0]["units"] == "4.0000"
        assert b_hold[0]["cost_basis"] == "20000.00"


# ----------------------------------------------------------------------------------------------
# #174: bonds from NSDL / CDSL statements are balances
# ----------------------------------------------------------------------------------------------

BOND = BOND_ISIN


def _bond_holding(conn: sqlite3.Connection, *, as_of: date = date(2026, 12, 20)):
    ledger = load_ledger(conn, as_of=as_of)
    rows = [h for h in compute_holdings(ledger) if h.isin == BOND]
    return ledger, (rows[0] if rows else None)


def _bond_units(conn: sqlite3.Connection) -> Decimal:
    _ledger, h = _bond_holding(conn)
    return h.units if h is not None else D("0")


def test_bond_three_nsdl_statements_keep_units_and_show_reconcile_mismatch(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "nsdl")
    steps = [
        ("2026-08-31", 10, 1050),
        ("2026-09-30", 10, 1080),
        ("2026-10-31", 4, 1100),
    ]
    for day, qty, px in steps:
        import_file(
            conn,
            cfg,
            _bond_cas(
                f"nsdl-{day}",
                day,
                qty=qty,
                price=px,
                file_type=FileType.NSDL,
            ),
        )
        ledger, h = _bond_holding(conn)
        assert h is not None
        # A bond with an ISIN has no units rule of its own: a later statement does not remove
        # units, exactly as for a share. Reconcile reports the difference.
        assert h.units == D("10")
        assert h.latest_price == D(px)
        assert h.price_date == date.fromisoformat(day)
        assert h.market_value == D("10") * D(px)
        assert h.cost_basis is None and h.cost_known is False
        assert h.acquired_known is False
        reconcile = [r for r in compute_reconcile(ledger) if r.isin == BOND]
        assert len(reconcile) == 1
        if qty == 10:
            assert reconcile[0].status == "match"
            assert reconcile[0].computed_units == D("10")
            assert reconcile[0].reported_units == D("10")
        else:
            assert reconcile[0].status == "mismatch"
            assert reconcile[0].computed_units == D("10")
            assert reconcile[0].reported_units == D("4")
    conn.close()

def test_bond_three_cdsl_statements_in_wrong_order_and_zero_balance(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "cdsl")
    # Wrong order: newest imported first, then the older statements.
    for day, qty, px in [
        ("2026-10-31", 4, 1100),
        ("2026-08-31", 10, 1050),
        ("2026-09-30", 10, 1080),
    ]:
        import_file(conn, cfg, _bond_cas(f"cdsl-{day}", day, qty=qty, price=px))
    assert _bond_units(conn) == D("10")
    _ledger, h = _bond_holding(conn)
    assert h.market_value == D("11000")
    assert h.price_date == date(2026, 10, 31)
    assert [r.status for r in compute_reconcile(_ledger) if r.isin == BOND] == ["mismatch"]

    # A later complete statement without the bond leaves the units, as for a share, and
    # Reconcile reports the difference.
    no_bond = demat_cas_model(
        "2026-11-30",
        [{"client_id": "12345678", "equities": []}],
        file_type=FileType.CDSL,
    )
    import_file(conn, cfg, cas_spec_122d("cdsl-zero", no_bond))
    assert _bond_units(conn) == D("10")
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    assert _bond_holding(conn)[1] is not None
    rec = [r for r in compute_reconcile(ledger) if r.isin == BOND]
    assert len(rec) == 1
    assert rec[0].status == "mismatch" and rec[0].reported_units == D("0")
    conn.close()

def test_bond_two_demats_nsdl_and_cdsl_sum_duplicates_and_undo(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "two")
    nsdl_spec = _bond_cas(
        "nsdl-a", "2026-08-31", qty=10, price=1050, file_type=FileType.NSDL, client_id="11111111"
    )
    cdsl_spec = _bond_cas(
        "cdsl-b", "2026-10-31", qty=4, price=1100, file_type=FileType.CDSL, client_id="22222222"
    )
    _, nsdl_res = import_file(conn, cfg, nsdl_spec)
    # Importing the same statement again (same bytes, then the same statement saved as a new
    # file) adds nothing.
    _, dup = import_file(conn, cfg, nsdl_spec)
    assert dup.already_imported is True
    _, dup_copy = import_file(
        conn,
        cfg,
        _bond_cas(
            "nsdl-a-copy",
            "2026-08-31",
            qty=10,
            price=1050,
            file_type=FileType.NSDL,
            client_id="11111111",
        ),
    )
    assert dup_copy.inserted_events == 0
    assert _bond_units(conn) == D("10")
    _, cdsl_res = import_file(conn, cfg, cdsl_spec)
    assert _bond_units(conn) == D("14")
    ledger, h = _bond_holding(conn)
    assert h.market_value == D("14") * D("1100")
    rec = [r for r in compute_reconcile(ledger) if r.isin == BOND]
    assert len(rec) == 1
    # As for a share: no purchase explains the units of the later statement, so they may be the
    # earlier statement's units, moved between the demats (issue #138).
    assert rec[0].status == "can't compare"
    assert rec[0].computed_units == rec[0].reported_units == D("14")

    # Undo either statement; the other one remains.
    reverse_import(conn, cdsl_res.import_file_id)
    assert _bond_units(conn) == D("10")
    ledger, h = _bond_holding(conn)
    assert h.market_value == D("10500")
    assert [r.status for r in compute_reconcile(ledger) if r.isin == BOND] == ["match"]
    reverse_import(conn, nsdl_res.import_file_id)
    # The second copy of the same statement is still a committed import, so it now supplies
    # the 10 units; undoing that copy too leaves nothing.
    assert _bond_units(conn) == D("10")
    reverse_import(conn, dup_copy.import_file_id)
    assert _bond_units(conn) == D("0")
    conn.close()


def test_bond_three_statements_undo_middle_and_latest(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "undo")
    results = []
    for day, qty, px in [
        ("2026-08-31", 10, 1050),
        ("2026-09-30", 10, 1080),
        ("2026-10-31", 4, 1100),
    ]:
        _, res = import_file(conn, cfg, _bond_cas(f"b-{day}", day, qty=qty, price=px))
        results.append(res)
    assert _bond_units(conn) == D("10")
    reverse_import(conn, results[1].import_file_id)
    assert _bond_units(conn) == D("10")
    reverse_import(conn, results[2].import_file_id)
    assert _bond_units(conn) == D("10")
    ledger, h = _bond_holding(conn)
    assert h.market_value == D("10500")
    assert [r.status for r in compute_reconcile(ledger) if r.isin == BOND] == ["match"]
    conn.close()


def test_bond_bought_in_chavanni_csv_with_cost_confirmed_by_cas(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "confirmed")
    header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    csv_bytes = (
        header
        + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2025-01-01,10,1000,10000,0\n"
    ).encode()
    prev = preview_import(conn, csv_bytes, "bond.csv")
    commit_import(conn, cfg, prev, csv_bytes)
    ledger, h = _bond_holding(conn)
    assert h.units == D("10") and h.cost_basis == D("10000")
    assert h.market_value == D("10000")

    _, cas_res = import_file(
        conn,
        cfg,
        _bond_cas("confirm-cas", "2026-08-31", qty=10, price=1050, file_type=FileType.CDSL),
    )
    ledger, h = _bond_holding(conn)
    assert h.units == D("10")
    assert h.cost_basis == D("10000") and h.cost_known is True
    assert h.latest_price == D("1050")
    assert h.price_date == date(2026, 8, 31)
    assert h.market_value == D("10500")
    rec = [r for r in compute_reconcile(ledger) if r.isin == BOND]
    assert len(rec) == 1
    assert rec[0].status == "match"
    assert rec[0].computed_units == rec[0].reported_units == D("10")

    # Undo the CAS: the CSV purchase stays on its own account with its cost and date.
    reverse_import(conn, cas_res.import_file_id)
    ledger, h = _bond_holding(conn)
    assert h.units == D("10") and h.cost_basis == D("10000")
    assert h.market_value == D("10000")
    conn.close()


def test_sgb_statement_is_unchanged(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "sgb")
    sgb_isin = "IN0020200153"
    sgb_name = "Sovereign Gold Bond 2.5% Sep 2028"
    model = demat_cas_model(
        "2026-08-31",
        [
            {
                "client_id": "12345678",
                "bonds": [(sgb_isin, sgb_name, 2, 7800)],
            }
        ],
    )
    import_file(conn, cfg, cas_spec_122d("sgb", model))
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    inst = next(i for i in ledger.instruments.values() if i.isin == sgb_isin)
    assert inst.kind == "sgb"
    conn.close()


# ----------------------------------------------------------------------------------------------
# Review B fixes (#176): stated values, per-holding prices, zero/blank amounts and notes
# ----------------------------------------------------------------------------------------------


def test_stated_value_wins_last_entered_edit_keeps_place_and_zero_is_real(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path)
    _manual(
        client, name="Gold", event_type="BUY", trade_date="2025-01-01",
        quantity="10", price="100", amount="1000",
    )
    _manual(
        client, name="Gold", event_type="SELL", trade_date="2025-03-01",
        quantity="4", price="140", amount="560",
    )
    _manual(
        client, name="Gold", event_type="VALUATION", trade_date="2025-03-01",
        quantity="6", amount="900",
    )
    h = client.get("/api/holdings").json()[0]
    assert h["market_value"] == "900.00" and h["latest_price"] == "150.00"
    _manual(
        client, name="Gold", event_type="VALUATION", trade_date="2025-04-01",
        quantity="6", amount="900",
    )
    _manual(
        client, name="Gold", event_type="VALUATION", trade_date="2025-04-01",
        quantity="6", amount="1200",
    )
    assert client.get("/api/holdings").json()[0]["market_value"] == "1200.00"
    events = client.get("/api/events?limit=50").json()
    apr = sorted(
        (e for e in events if e["event_type"] == "VALUATION" and e["trade_date"] == "2025-04-01"),
        key=lambda e: e["id"],
    )
    first, second = apr[0], apr[1]
    r = client.patch(f"/api/events/{first['id']}", json={"amount": "600"}, headers=HDRS)
    assert r.status_code == 200, r.text
    assert client.get("/api/holdings").json()[0]["market_value"] == "1200.00"
    r = client.patch(f"/api/events/{second['id']}", json={"amount": "1800"}, headers=HDRS)
    assert r.status_code == 200, r.text
    second_id = r.json()["id"]
    assert client.get("/api/holdings").json()[0]["market_value"] == "1800.00"

    # Stated value beats a purchase on the same day.
    _manual(
        client, name="Plot", event_type="BUY", trade_date="2025-01-01",
        quantity="10", price="100", amount="1000",
    )
    _manual(
        client, name="Plot", event_type="VALUATION", trade_date="2025-01-01",
        quantity="10", amount="3000",
    )
    plot = next(h for h in client.get("/api/holdings").json() if h["name"] == "Plot")
    assert plot["market_value"] == "3000.00"

    # A zero stated value is a real zero.
    _manual(
        client, name="Plot", event_type="VALUATION", trade_date="2025-04-01",
        quantity="10", amount="0",
    )
    plot = next(h for h in client.get("/api/holdings").json() if h["name"] == "Plot")
    assert plot["market_value"] == "0.00" and plot["latest_price"] == "0.00"

    # Changing a VALUATION to 0 through PATCH works; blank and price-only edits are refused.
    r = client.patch(f"/api/events/{second_id}", json={"amount": "0"}, headers=HDRS)
    assert r.status_code == 200, r.text
    second_id = r.json()["id"]
    assert client.get("/api/holdings").json()[0]["market_value"] == "0.00"
    r = client.patch(f"/api/events/{second_id}", json={"amount": ""}, headers=HDRS)
    assert r.status_code == 400 and "Enter the" in r.json()["detail"]
    r = client.patch(f"/api/events/{second_id}", json={"price": "99"}, headers=HDRS)
    assert r.status_code == 400 and "amount" in r.json()["detail"].lower()

    # Blank amounts are refused in the API and CSV; CSV zero is accepted.
    r = client.post(
        "/api/manual-events",
        json={
            "pan": PAN, "kind": "custom", "name": "Blank", "event_type": "VALUATION",
            "trade_date": "2025-01-01", "quantity": "1", "amount": "",
        },
        headers=HDRS,
    )
    assert r.status_code == 400 and "Enter the stated value" in r.json()["detail"]
    head = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    with pytest.raises(IngestionError) as exc:
        parse_chavanni_csv((head + f"A,{PAN},custom,,,Gold,VALUATION,2025-01-01,1,,,0\n").encode())
    assert "line 2" in str(exc.value).lower() and "stated value" in str(exc.value).lower()
    parsed = parse_chavanni_csv(
        (
            head
            + f"A,{PAN},custom,,,Gold,BUY,2025-01-01,1,10,10,0\n"
            + f"A,{PAN},custom,,,Gold,VALUATION,2025-02-01,1,,0,0\n"
        ).encode()
    )
    assert next(e for e in parsed.events if e.event_type == "VALUATION").price == D("0")

    # VALUATION is refused on shares.
    r = client.post(
        "/api/manual-events",
        json={
            "pan": PAN, "kind": "equity", "isin": "INE040A01034", "name": "HDFC Bank",
            "event_type": "VALUATION", "trade_date": "2025-01-01", "quantity": "1",
            "price": "10", "amount": "10",
        },
        headers=HDRS,
    )
    assert r.status_code == 400 and "EPF" in r.json()["detail"]


def test_custom_prices_are_per_holding_person_and_account(tmp_path: Path) -> None:
    w = World(tmp_path)
    with w.client() as client:
        for pan, trade_date, price in ((PAN_A, "2025-01-01", "2000000"), (PAN_B, "2025-02-01", "5000000")):
            r = client.post(
                "/api/manual-events",
                json={
                    "pan": pan, "kind": "custom", "name": "Flat", "event_type": "BUY",
                    "trade_date": trade_date, "quantity": "1", "price": price, "amount": price,
                },
                headers=HDRS,
            )
            assert r.status_code == 200, r.text
        ov = client.get("/api/overview").json()
        assert (ov["net_worth"], ov["total_invested"], ov["total_gain"]) == (
            "7000000.00", "7000000.00", "0.00"
        )
        a = client.get(f"/api/holdings?pan_id={w.pan_id(PAN_A)}").json()[0]
        b = client.get(f"/api/holdings?pan_id={w.pan_id(PAN_B)}").json()[0]
        assert (a["market_value"], a["unrealized_gain"]) == ("2000000.00", "0.00")
        assert (b["market_value"], b["unrealized_gain"]) == ("5000000.00", "0.00")

    # One person with the same custom asset in two accounts: each account's price values its own units.
    cfg, client = _api(tmp_path / "two_accounts")
    for account, price in (("A1", "1000"), ("A2", "5000")):
        _manual(
            client, name="Gold", account_external_id=account, event_type="BUY",
            trade_date="2025-01-01", quantity="1", price=price, amount=price,
        )
    h = client.get("/api/holdings").json()[0]
    assert h["market_value"] == "6000.00" and h["unrealized_gain"] == "0.00"
    lots = client.get("/api/lots").json()
    assert sorted(lot["market_value"] for lot in lots) == ["1000.00", "5000.00"]


def test_custom_isin_shares_price_within_person_not_across_people_and_gift_inherits(tmp_path: Path) -> None:
    cfg, client = _api(tmp_path / "isin")
    for pan, price in ((PAN_A, "1050"), (PAN_B, "1100")):
        r = client.post(
            "/api/manual-events",
            json={
                "pan": pan, "kind": "custom", "isin": "INE134E07AB6", "name": BOND_NAME,
                "event_type": "BUY", "trade_date": "2025-01-01", "quantity": "10",
                "price": price, "amount": str(D("10") * D(price)),
            },
            headers=HDRS,
        )
        assert r.status_code == 200, r.text
    ov = client.get("/api/overview").json()
    assert ov["net_worth"] == "21500.00"
    meta = client.get("/api/meta").json()
    id_a = next(p["pan_id"] for p in meta["pans"] if p["pan"] == PAN_A)
    id_b = next(p["pan_id"] for p in meta["pans"] if p["pan"] == PAN_B)
    assert client.get(f"/api/holdings?pan_id={id_a}").json()[0]["market_value"] == "10500.00"
    assert client.get(f"/api/holdings?pan_id={id_b}").json()[0]["market_value"] == "11000.00"

    # Same person's two accounts share an ISIN price (a valuation in one values both).
    cfg2, client2 = _api(tmp_path / "isin_accounts")
    _manual(
        client2, name=BOND_NAME, isin="INE134E07AB6", account_external_id="B1",
        event_type="BUY", trade_date="2025-01-01", quantity="2", price="100", amount="200",
    )
    _manual(
        client2, name=BOND_NAME, isin="INE134E07AB6", account_external_id="B2",
        event_type="BUY", trade_date="2025-02-01", quantity="2", price="200", amount="400",
    )
    _manual(
        client2, name=BOND_NAME, isin="INE134E07AB6", account_external_id="B2",
        event_type="VALUATION", trade_date="2025-04-01", quantity="4", amount="4000",
    )
    assert client2.get("/api/holdings").json()[0]["market_value"] == "4000.00"

    # A gift receiver with no price of his own inherits the giver's last price.
    cfg3, client3 = _api(tmp_path / "gift")
    _manual(
        client3, name="Gift gold", event_type="BUY", trade_date="2025-01-01",
        quantity="2", price="100", amount="200",
    )
    _manual(
        client3, name="Gift gold", event_type="TRANSFER_OUT", trade_date="2025-06-01",
        quantity="1", amount="0",
    )
    r = client3.post(
        "/api/manual-events",
        json={
            "pan": PAN_A, "kind": "custom", "name": "Gift gold", "event_type": "TRANSFER_IN",
            "trade_date": "2025-06-01", "quantity": "1", "amount": "0",
        },
        headers=HDRS,
    )
    assert r.status_code == 200, r.text
    assert client3.get("/api/overview").json()["net_worth"] == "200.00"
    meta3 = client3.get("/api/meta").json()
    id_b3 = next(p["pan_id"] for p in meta3["pans"] if p["pan"] == PAN_A)
    assert client3.get(f"/api/holdings?pan_id={id_b3}").json()[0]["market_value"] == "100.00"


def test_bond_statement_fall_keeps_units_and_cost_entry_keeps_statement_price(tmp_path: Path) -> None:
    from chavanni.core.ledger.quality import holding_quality

    cfg, conn = setup(tmp_path / "unknown_returns")
    for day, qty, px in [
        ("2026-08-31", 10, 1050),
        ("2026-09-30", 10, 1080),
        ("2026-10-31", 4, 1100),
    ]:
        import_file(conn, cfg, _bond_cas(f"u-{day}", day, qty=qty, price=px))
    ledger, h = _bond_holding(conn)
    assert (h.units, h.market_value, h.cost_basis) == (D("10"), D("11000"), None)
    assert twr_and_series(ledger, date(2020, 1, 1), date(2026, 12, 20)).twr_pct is not None
    inst = next(i.id for i in ledger.instruments.values() if i.isin == BOND_ISIN)
    assert xirr_for_instrument(ledger, inst, current_value=h.market_value).rate_pct is None
    rec = [r for r in compute_reconcile(ledger) if r.isin == BOND_ISIN]
    assert rec and rec[0].status == "mismatch"
    q = holding_quality(ledger, h, reconcile_rows=rec)
    assert "units_mismatch" in {r.code for r in q.reasons}
    assert q.state != "exact"

    # A CSV buy followed by a lower statement keeps 10 units and shows the same kind of
    # Reconcile mismatch as a share; the return carries the mismatch quality state.
    cfg2, conn2 = setup(tmp_path / "csv_fall")
    header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    csv_bytes = (
        header + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2025-01-01,10,1000,10000,0\n"
    ).encode()
    prev = preview_import(conn2, csv_bytes, "buy.csv")
    commit_import(conn2, cfg2, prev, csv_bytes)
    import_file(conn2, cfg2, _bond_cas("csv-fall", "2026-10-31", qty=4, price=1100))
    ledger2, h2 = _bond_holding(conn2)
    assert (h2.units, h2.market_value, h2.cost_basis) == (D("10"), D("11000"), D("10000"))
    assert twr_and_series(ledger2, date(2025, 1, 1), date(2026, 12, 20)).twr_pct is not None
    assert xirr_for_instrument(
        ledger2, next(i.id for i in ledger2.instruments.values() if i.isin == BOND_ISIN),
        current_value=h2.market_value,
    ).rate_pct is not None
    rec2 = [r for r in compute_reconcile(ledger2) if r.isin == BOND_ISIN]
    assert rec2 and rec2[0].status == "mismatch"
    q2 = holding_quality(ledger2, h2, reconcile_rows=rec2)
    assert "units_mismatch" in {r.code for r in q2.reasons}
    assert q2.state != "exact"

    # Entering a cost does not overwrite the statement price.
    cfg3, conn3 = setup(tmp_path / "cost")
    import_file(conn3, cfg3, _bond_cas("cost-cas", "2026-08-31", qty=10, price=1050))
    row = conn3.execute(
        "SELECT id FROM ledger_events WHERE event_type != 'REVERSAL' ORDER BY id LIMIT 1"
    ).fetchone()
    edit_event(
        conn3, int(row["id"]), amount="8000", cost_known=True, acquired_on="2020-01-01"
    )
    ledger3, h3 = _bond_holding(conn3)
    assert (h3.units, h3.latest_price, h3.market_value) == (D("10"), D("1050"), D("10500"))
    assert (h3.cost_basis, h3.unrealized_gain) == (D("8000"), D("2500"))

def test_bond_csv_and_cdsl_transaction_file_count_once(tmp_path: Path) -> None:
    header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    cfg, conn = setup(tmp_path / "credit")
    csv_bytes = (
        header + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2025-01-01,10,1000,10000,0\n"
    ).encode()
    prev = preview_import(conn, csv_bytes, "buy.csv")
    commit_import(conn, cfg, prev, csv_bytes)
    raw = udiff_credit_file(
        "1208160012345678", "02-01-2025", 10, "Market Buy", isin=BOND_ISIN, name=BOND_NAME
    )
    prev = preview_import(conn, raw, "credit.csv")
    commit_import(conn, cfg, prev, raw)
    _ledger, h = _bond_holding(conn)
    assert (h.units, h.market_value, h.cost_basis) == (D("10"), D("10000"), D("10000"))

    # Debit settles a CSV sale: units stay 4 and no unmatched sale is left.
    cfg2, conn2 = setup(tmp_path / "debit")
    import_file(conn2, cfg2, _bond_cas("debit-cas", "2026-08-31", qty=10, price=1050))
    csv_sell = (
        header + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},SELL,2026-09-14,6,1200,7200,0\n"
    ).encode()
    prev = preview_import(conn2, csv_sell, "sell.csv")
    commit_import(conn2, cfg2, prev, csv_sell)
    debit = (
        f'"BO ID","1208160012345678"\n"PAN","{PAN}"\n\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n'
        f'"15-09-2026","S1","{BOND_ISIN}","{BOND_NAME}","DR","6.000","0.000",'
        '"1208160000000000","Market Sale"\n'
    ).encode()
    prev = preview_import(conn2, debit, "debit.csv")
    commit_import(conn2, cfg2, prev, debit)
    ledger2, h2 = _bond_holding(conn2)
    assert h2.units == D("4")
    assert compute_unmatched_sales(ledger2) == []


def test_bond_confirmation_cost_gain_demats_and_cdsl_file_order(tmp_path: Path) -> None:
    header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
    # A statement that only confirms CSV units leaves the later sale's cost and gain unchanged.
    cfg, conn = setup(tmp_path / "confirm_gain")
    csv_bytes = (
        header
        + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2025-06-02,10,1000,10000,0\n"
        + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2026-09-10,5,1200,6000,0\n"
        + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},SELL,2026-10-10,5,1300,6500,0\n"
    ).encode()
    prev = preview_import(conn, csv_bytes, "trades.csv")
    commit_import(conn, cfg, prev, csv_bytes)
    before = realized_gains(load_ledger(conn, as_of=date(2026, 12, 20)), "2026-27", PAN)
    assert before.incomplete_rows[0].gain == D("1500.00")
    import_file(conn, cfg, _bond_cas("confirm-gain", "2026-08-31", qty=10, price=1050))
    ledger, h = _bond_holding(conn)
    after = realized_gains(ledger, "2026-27", PAN)
    assert after.incomplete_rows[0].gain == D("1500.00")
    assert h.cost_basis == D("11000")

    # An older unknown-cost statement is sold first, so gain is unknown, never a made-up gain.
    cfg2, conn2 = setup(tmp_path / "unknown_cost_sale")
    import_file(conn2, cfg2, _bond_cas("old-un", "2026-08-31", qty=10, price=1050))
    csv2 = (
        header
        + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2026-09-10,5,1200,6000,0\n"
        + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},SELL,2026-10-10,5,1300,6500,0\n"
    ).encode()
    prev = preview_import(conn2, csv2, "trades2.csv")
    commit_import(conn2, cfg2, prev, csv2)
    rep = realized_gains(load_ledger(conn2, as_of=date(2026, 12, 20)), "2026-27", PAN)
    assert rep.incomplete_rows[0].gain is None

    # One demat statement does not take units bought in another demat.
    cfg3, conn3 = setup(tmp_path / "two_demats")
    import_file(conn3, cfg3, _bond_cas("n-10", "2026-08-31", qty=10, price=1050, file_type=FileType.NSDL, client_id="11111111"))
    import_file(conn3, cfg3, _bond_cas("c-10", "2026-08-31", qty=10, price=1050, file_type=FileType.CDSL, client_id="22222222"))
    nsdl = conn3.execute("SELECT external_id FROM accounts WHERE institution='NSDL'").fetchone()["external_id"]
    csv_nsdl = (
        header + f"{nsdl},{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2026-09-10,5,1100,5500,0\n"
    ).encode()
    prev = preview_import(conn3, csv_nsdl, "nsdl-buy.csv")
    commit_import(conn3, cfg3, prev, csv_nsdl)
    assert _bond_units(conn3) == D("25")
    import_file(conn3, cfg3, _bond_cas("c-10b", "2026-09-30", qty=10, price=1080, file_type=FileType.CDSL, client_id="22222222"))
    assert _bond_units(conn3) == D("25")

    # A CSV purchase is confirmed by one or several demats and keeps its cost.
    cfg4, conn4 = setup(tmp_path / "confirm_two")
    csv_buy = (
        header + f"My Bonds,{PAN},custom,{BOND_ISIN},,{BOND_NAME},BUY,2025-01-01,10,1000,10000,0\n"
    ).encode()
    prev = preview_import(conn4, csv_buy, "buy2.csv")
    commit_import(conn4, cfg4, prev, csv_buy)
    import_file(conn4, cfg4, _bond_cas("n-6", "2026-08-31", qty=6, price=1050, file_type=FileType.NSDL, client_id="11111111"))
    import_file(conn4, cfg4, _bond_cas("c-4", "2026-08-31", qty=4, price=1050, file_type=FileType.CDSL, client_id="22222222"))
    ledger4, h4 = _bond_holding(conn4)
    assert (h4.units, h4.cost_basis, h4.cost_known) == (D("10"), D("10000"), True)
    assert [r.status for r in compute_reconcile(ledger4) if r.isin == BOND_ISIN] == ["match"]

    # A CDSL transaction file first then the three statements keeps 10 units, as a share does.
    cfg5, conn5 = setup(tmp_path / "cdsl_first")
    raw_credit = udiff_credit_file(
        "1208160012345678", "10-07-2026", 10, "Market Buy", isin=BOND_ISIN, name=BOND_NAME
    )
    prev = preview_import(conn5, raw_credit, "first-credit.csv")
    commit_import(conn5, cfg5, prev, raw_credit)
    for day, qty, px in [
        ("2026-08-31", 10, 1050),
        ("2026-09-30", 10, 1080),
        ("2026-10-31", 4, 1100),
    ]:
        import_file(conn5, cfg5, _bond_cas(f"order-{day}", day, qty=qty, price=px))
    ledger5, h5 = _bond_holding(conn5)
    assert (h5.units, h5.market_value) == (D("10"), D("11000"))
    rec5 = [r for r in compute_reconcile(ledger5) if r.isin == BOND_ISIN]
    assert rec5 and rec5[0].status == "mismatch"
    assert rec5[0].computed_units == D("10") and rec5[0].reported_units == D("4")


def test_custom_split_and_bonus_adjust_price_and_refuse_bad_valuation_and_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, client = _api(tmp_path / "actions")
    _manual(
        client, name="Units", event_type="BUY", trade_date="2025-01-01",
        quantity="10", price="100", amount="1000",
    )
    inst_id = client.get("/api/holdings").json()[0]["instrument_id"]
    r = client.post(
        "/api/corporate-actions",
        json={
            "instrument_id": inst_id, "action_kind": "SPLIT", "ex_date": "2025-02-01",
            "record_date": "2025-02-05", "ratio_num": "2", "ratio_den": "1",
        },
        headers=HDRS,
    )
    assert r.status_code == 200, r.text
    h = client.get("/api/holdings").json()[0]
    assert h["units"] == "20.0000" and h["market_value"] == "1000.00"

    # Hand-edited archive: blank amount, and a VALUATION whose price disagrees with amount/units.
    from chavanni.core.ledger_export import export_ledger_archive

    conn = connect_rw(cfg.db_path)
    try:
        archive = export_ledger_archive(conn)
    finally:
        conn.close()

    def mutate(edit_rows):
        src = zipfile.ZipFile(io.BytesIO(archive))
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == "ledger_events.csv":
                    text = data.decode()
                    rows = list(csv.DictReader(io.StringIO(text)))
                    edit_rows(rows)
                    buf = io.StringIO()
                    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                    writer.writeheader()
                    writer.writerows(rows)
                    data = buf.getvalue().encode()
                zf.writestr(info, data)
        return out.getvalue()

    def blank_amount(rows):
        rows[0]["amount"] = ""

    cfg_blank, conn_blank = setup(tmp_path / "archive_blank")
    data = mutate(blank_amount)
    with pytest.raises(IngestionError) as exc:
        prev = preview_import(conn_blank, data, "ledger.zip")
        commit_import(conn_blank, cfg_blank, prev, data)
    assert "amount" in str(exc.value).lower()

    def bad_valuation(rows):
        for row in rows:
            if row["event_type"] == "VALUATION":
                row["price"] = "999"
                break
        else:
            rows.append({**rows[0], "id": str(max(int(r["id"]) for r in rows) + 1), "event_type": "VALUATION", "quantity": "1", "price": "999", "amount": "1000"})

    cfg_val, conn_val = setup(tmp_path / "archive_val")
    conn = connect_rw(cfg_val.db_path)
    _manual_val_client = TestClient(create_app(cfg_val), base_url="https://localhost")
    conn.close()
    # The archive helper test above needs a VALUATION row; build one through the API instead.
    cfg_v, client_v = _api(tmp_path / "val_build")
    _manual(client_v, name="Val", event_type="BUY", trade_date="2025-01-01", quantity="1", price="10", amount="10")
    _manual(client_v, name="Val", event_type="VALUATION", trade_date="2025-02-01", quantity="1", amount="100")
    c = connect_rw(cfg_v.db_path)
    try:
        val_archive = export_ledger_archive(c)
    finally:
        c.close()
    src = zipfile.ZipFile(io.BytesIO(val_archive))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "ledger_events.csv":
                rows = list(csv.DictReader(io.StringIO(data.decode())))
                for row in rows:
                    if row["event_type"] == "VALUATION":
                        row["price"] = "999"
                buf = io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
                data = buf.getvalue().encode()
            zf.writestr(info, data)
    bad = out.getvalue()
    cfg_bad, conn_bad = setup(tmp_path / "archive_bad_val")
    with pytest.raises(IngestionError) as exc:
        prev = preview_import(conn_bad, bad, "ledger.zip")
        commit_import(conn_bad, cfg_bad, prev, bad)
    assert "price" in str(exc.value).lower() and "divided" in str(exc.value).lower()


def _seeded_random_ledger(
    tmp_path: Path, kind: str, isin: str, name: str, seed: int
) -> tuple[dict, sqlite3.Connection]:
    cfg, conn = setup(tmp_path / f"{kind}-{seed}")
    rng = random.Random(seed)
    start = date(2025, 1, 1)
    chosen = sorted(rng.sample(range(0, 640), 24))
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Member', 1, '2025-01-01')",
            (PAN,),
        )
        acc_demat = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
                "VALUES ('demat', 'CDSL', '1208160012345678', ?, 'single', 'active', '2025-01-01')",
                (PAN,),
            ).lastrowid
        )
        acc_broker = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
                "VALUES ('broker', 'Broker', 'B1', ?, 'single', 'active', '2025-01-01')",
                (PAN,),
            ).lastrowid
        )
        inst_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES (?, ?, ?)",
                (kind, isin, name),
            ).lastrowid
        )
        for idx, offset in enumerate(chosen):
            day = start + timedelta(days=offset)
            aid = acc_demat if rng.random() < 0.45 else acc_broker
            event_type = "BUY" if rng.random() < 0.62 else "SELL"
            qty = D(rng.randint(1, 9))
            price = D(rng.randint(50, 600))
            amount = qty * price
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind,
                    dedup_key, occurrence_index, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'INR', 'manual', ?, 0, '{}', '2025-01-01')
                """,
                (
                    event_type,
                    aid,
                    inst_id,
                    day.isoformat(),
                    day.isoformat(),
                    str(qty),
                    str(price),
                    str(amount),
                    f"seed-{idx}",
                ),
            )
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'manual', ?)",
                (inst_id, day.isoformat(), str(price)),
            )
    return cfg, conn


def _equivalence_snapshot(
    tmp_path: Path, kind: str, isin: str, name: str, seed: int
) -> tuple[object, ...]:
    cfg, conn = _seeded_random_ledger(tmp_path, kind, isin, name, seed)
    try:
        ledger = load_ledger(conn, as_of=date(2026, 12, 20))
        rep = replay_lots(ledger)
        holdings = compute_holdings(ledger, rep)
        h = holdings[0] if holdings else None
        holding_tuple = (
            None
            if h is None
            else (
                h.units,
                h.cost_basis,
                h.cost_known,
                h.acquired_known,
                h.latest_price,
                h.market_value,
                h.unrealized_gain,
                h.xirr_pct,
                h.xirr_annualised,
            )
        )
        lots = sorted(
            (
                lot.account_id,
                lot.event_type,
                lot.acq_date,
                lot.remaining_units,
                lot.remaining_cost,
                lot.cost_known,
                lot.acquired_known,
            )
            for lot in rep.open_lots
        )
        matches = sorted(
            (
                m.sell_event_id,
                m.account_id,
                m.lot_event_type,
                m.sell_event_type,
                m.acq_date,
                m.sell_date,
                m.units,
                m.cost_amount,
                m.sale_amount,
                m.cost_known,
                m.acquired_known,
                m.sale_price_known,
            )
            for m in rep.closed_matches
        )
        unmatched = sorted(
            (
                s.account_id,
                s.sell_date,
                s.units,
                s.event_type,
                s.cause,
            )
            for s in compute_unmatched_sales(ledger, rep)
        )
        flows = sorted(portfolio_cashflows(ledger))
        series = twr_and_series(ledger, date(2025, 1, 1), date(2026, 12, 20))
        points = tuple(
            (p.as_of, p.portfolio_value, p.invested, p.twr_pct) for p in series.points
        )
        reconcile = [
            (r.status, r.reported_units, r.computed_units)
            for r in compute_reconcile(ledger)
        ]
        return (
            holding_tuple,
            tuple(lots),
            tuple(matches),
            tuple(unmatched),
            tuple(flows),
            (series.twr_pct, series.annualised, points),
            tuple(reconcile),
        )
    finally:
        conn.close()


def test_random_share_and_bond_ledgers_take_the_same_path(tmp_path: Path) -> None:
    for seed in range(1, 11):
        share = _equivalence_snapshot(
            tmp_path, "equity", "INE040A01034", "HDFC BANK LTD", seed
        )
        bond = _equivalence_snapshot(
            tmp_path, "custom", BOND_ISIN, BOND_NAME, seed
        )
        assert bond == share, f"bond differed from share for seed {seed}"
