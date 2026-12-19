"""Issue #174 and #176: custom assets and bonds are counted in units, and their tax is by hand."""

from __future__ import annotations

import io
import sqlite3
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from casparser.enums import FileType
from fastapi.testclient import TestClient

from ca_world import PAN_B, World
from chavanni.core import clock
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    twr_and_series,
    xirr_for_instrument,
)
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, compute_reconcile, load_ledger
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from fix122c_helpers import PAN, demat_cas_model, import_file, setup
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
        assert "row 2" in str(exc.value).lower()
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


def test_bond_three_nsdl_statements_newest_balance_units_cost_and_reconcile(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "nsdl")
    steps = [
        ("2026-08-31", 10, 1050, D("10500")),
        ("2026-09-30", 10, 1080, D("10800")),
        ("2026-10-31", 4, 1100, D("4400")),
    ]
    for day, qty, px, expected_value in steps:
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
        assert h.units == D(qty)
        assert h.latest_price == D(px)
        assert h.price_date == date.fromisoformat(day)
        assert h.market_value == expected_value
        assert h.cost_basis is None and h.cost_known is False
        assert h.acquired_known is False
        reconcile = [r for r in compute_reconcile(ledger) if r.isin == BOND]
        assert len(reconcile) == 1
        assert reconcile[0].status == "match"
        assert reconcile[0].computed_units == D(qty)
        assert reconcile[0].reported_units == D(qty)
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
    assert _bond_units(conn) == D("4")
    _ledger, h = _bond_holding(conn)
    assert h.market_value == D("4400")
    assert h.price_date == date(2026, 10, 31)
    assert [r.status for r in compute_reconcile(_ledger) if r.isin == BOND] == ["match"]

    # A later complete statement without the bond makes the balance zero.
    no_bond = demat_cas_model(
        "2026-11-30",
        [{"client_id": "12345678", "equities": []}],
        file_type=FileType.CDSL,
    )
    import_file(conn, cfg, cas_spec_122d("cdsl-zero", no_bond))
    assert _bond_units(conn) == D("0")
    assert _bond_holding(conn)[1] is None
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    rec = [r for r in compute_reconcile(ledger) if r.isin == BOND]
    assert len(rec) == 1
    assert rec[0].status == "match" and rec[0].reported_units == D("0")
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
    assert rec[0].status == "match"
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
    assert _bond_units(conn) == D("4")
    reverse_import(conn, results[1].import_file_id)
    assert _bond_units(conn) == D("4")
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
