"""Tax harvesting with a move of one share and an earlier sale of another (issue #202)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.rounding import to_paisa
from chavanni.core.tax.bonus_stripping import indian_fy
from chavanni.core.tax.gains import tax_harvesting
from chavanni.core.tax.rules import format_inr
from test_event_edit_validation import _patch, demo  # noqa: F401
from test_issue183_demat_statement_units import _statement_spec
from test_issue191_same_day_units import PAN_A, World, _add_demat, _import, chavanni_file

SOLD = ("equity", "INE040A01034", "", "HDFC BANK LTD")
MOVED = ("equity", "INE009A01021", "", "INFOSYS LTD")
DEMAT = "1208160011111111"
DEMAT_2 = "1208160022222222"


def test_harvest_works_when_another_share_moved_between_own_demats(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 18, 6, tzinfo=UTC))
    w = World(tmp_path)
    _add_demat(w, DEMAT)
    _add_demat(w, DEMAT_2)
    today = clock.today_ist()
    day = {n: (today - timedelta(days=n)).isoformat() for n in (90, 80, 70, 60)}
    rows = [
        (DEMAT, PAN_A, *SOLD, "BUY", day[90], 10, 100, 1000, 0),
        (DEMAT, PAN_A, *SOLD, "SELL", day[80], 4, 1000, 4000, 0),
        (DEMAT, PAN_A, *MOVED, "BUY", day[90], 5, 200, 1000, 0),
        (DEMAT, PAN_A, *MOVED, "TRANSFER_OUT", day[70], 5, 0, 0, 0),
        (DEMAT_2, PAN_A, *MOVED, "TRANSFER_IN", day[70], 5, 0, 0, 0),
    ]
    _import(w, chavanni_file(rows), "trades.csv", None)
    # The statement shows 20 units where 6 are left, so it adds 14 after the sale.
    spec, model = _statement_spec(
        "s", (today - timedelta(days=60)).strftime("%d-%m-%Y"), "11111111", SOLD[1], SOLD[3], 20
    )
    _import(w, spec["raw"], spec["name"], model)
    with write_tx(w.conn):
        for isin, price in ((SOLD[1], "80"), (MOVED[1], "150")):
            w.conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
                "SELECT id, ?, 'nse_bhavcopy', ?, 'INR' FROM instruments WHERE isin = ?",
                (today.isoformat(), price, isin),
            )
    opening = next(e for e in load_ledger(w.conn).listed_events if e.event_type == "OPENING_LOT")
    edit_event(
        w.conn, opening.id, amount="1400", cost_known=True, acquired_on=day[70], display_units=D("14")
    )
    res = tax_harvesting(load_ledger(w.conn), indian_fy(today), PAN_A)
    # A gain of 3,600 this year: 20 units bought at 100 each are now worth 80 each.
    assert [(x.instrument_name, x.units) for x in res.loss_suggestions] == [
        ("HDFC BANK LTD", D("20")),
        ("INFOSYS LTD", D("5")),
    ]


def test_rounding_takes_very_large_values():
    assert to_paisa(D("668333490431367873515393688.784")) == D("668333490431367873515393688.78")
    assert format_inr(D("999999999999998000000000000000"), 2).endswith(",00,000.00")


@pytest.mark.parametrize("kind", ["equity", "mutual_fund"])
def test_pages_open_with_the_largest_values_that_can_be_entered(demo, kind: str):  # noqa: F811
    _cfg, conn, client = demo
    row = conn.execute(
        "SELECT le.id, le.instrument_id FROM ledger_events le JOIN instruments i "
        "ON i.id = le.instrument_id WHERE i.kind = ? AND le.event_type = 'BUY' LIMIT 1",
        (kind,),
    ).fetchone()
    big = "999999999999999"
    r = _patch(
        client, row["id"], {"quantity": big, "price": "1", "amount": big, "confirm_shortfall": True}
    )
    assert r.status_code == 200, r.text
    with write_tx(conn):
        conn.execute("UPDATE prices SET price = ? WHERE instrument_id = ?", (big, row["instrument_id"]))
    meta = client.get("/api/meta").json()
    paths = [
        "/api/overview", "/api/holdings", "/api/holdings/summary", "/api/lots", "/api/data-health",
        "/api/analytics/look-through", "/api/reconcile", f"/api/holdings/{row['instrument_id']}",
    ]
    for pan in meta["pans"]:
        for page in ("gains", "gains/harvest", "gains/schedule-112a.csv", "tax-pack.zip"):
            paths.append(f"/api/{page}?fy={meta['current_fy']}&pan_id={pan['pan_id']}")
    client = TestClient(
        client.app, base_url="https://localhost", cookies=client.cookies, raise_server_exceptions=False
    )
    assert {p: client.get(p).status_code for p in paths} == dict.fromkeys(paths, 200)
