"""Opening balances and transfers with no real cost or purchase date (issue #13).

A demat or summary CAS lists units and market value, not cost or purchase date; a CDSL credit says
units arrived, not what they cost. None of that may turn into a made-up cost, gain, XIRR, term or
tax figure. All PANs, names, account numbers and statements here are made up.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import ImportResult
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.pans import pan_ids
from chavanni.core.tax.gains import has_approaching_ltcg_lot, realized_gains, tax_harvesting
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

FIXTURES = Path(__file__).parent / "fixtures"
PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
FY = "2026-27"
TODAY = date(2026, 12, 10)
STMT_END = "2026-11-30"
DEMAT_EXT = "12081600-99998888"

HDFC = "INE040A01034"
INFY = "INE009A01021"
TCS = "INE467B01029"
FUND = "INF999Z01AB1"
FUND2 = "INF999Z01CD2"

ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _demat_cas(
    equities: list[tuple[str, str, str, str]],
    funds: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "file_type": "CDSL",
        "statement_period": {"from": "2026-11-01", "to": STMT_END},
        "investor_info": {"name": "Test Investor"},
        "accounts": [
            {
                "name": "Example Broking",
                "type": "CDSL Demat Account",
                "dp_id": "12081600",
                "client_id": "99998888",
                "owners": [{"name": "Test Investor", "PAN": PAN}],
                "equities": [
                    {
                        "name": name,
                        "isin": isin,
                        "num_shares": qty,
                        "price": px,
                        "value": str(Decimal(qty) * Decimal(px)),
                        "symbol": name.split()[0].upper(),
                        "exchange": "NSE",
                    }
                    for isin, name, qty, px in equities
                ],
                "mutual_funds": funds or [],
                "bonds": [],
            }
        ],
    }


EQUITIES = [(HDFC, "HDFCBANK Ltd", "10", "1780"), (INFY, "INFY Ltd", "5", "1900")]


def _import_cas(conn: sqlite3.Connection, cfg: Config, data: dict[str, Any], raw: bytes) -> ImportResult:
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=data):
        prev = preview_import(conn, raw, "demat.pdf")
        return commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )


def _import_file(conn: sqlite3.Connection, cfg: Config, raw: bytes, name: str) -> ImportResult:
    prev = preview_import(conn, raw, name)
    return commit_import(
        conn, cfg, prev, raw, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts}
    )


def _inst_id(conn: sqlite3.Connection, isin: str) -> int:
    return int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()["id"])


def _price(conn: sqlite3.Connection, isin: str, px: str, on: str = "2026-12-09") -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', ?)",
            (_inst_id(conn, isin), on, px),
        )


def _active_event_id(conn: sqlite3.Connection, isin: str, event_type: str = "OPENING_LOT") -> int:
    row = conn.execute(
        """
        SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE i.isin = ? AND le.event_type = ?
          AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
        ORDER BY le.id DESC LIMIT 1
        """,
        (isin, event_type),
    ).fetchone()
    return int(row["id"])


def _pid(conn: sqlite3.Connection) -> str:
    return pan_ids(conn)[PAN]


def _client(cfg: Config, conn: sqlite3.Connection) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _mcp(cfg: Config, tool: str, args: dict[str, Any]) -> Any:
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    return sc.get("result", sc)


def _manual(client: TestClient, **body: str) -> int:
    payload = {"pan": PAN, **body}
    r = client.post("/api/manual-events", json=payload, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return int(r.json()["event_id"])


def _demat_with_prices(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg, conn = _setup(tmp_path)
    _import_cas(conn, cfg, _demat_cas(EQUITIES), b"%PDF-1.4 made-up demat cas")
    _price(conn, HDFC, "1800")
    _price(conn, INFY, "1950")
    return cfg, conn


# --------------------------------------------------------------------------------------
# Done when: importing a demat CAS alone shows value, "cost unknown", and no gain or XIRR
# --------------------------------------------------------------------------------------


def test_demat_cas_alone_shows_value_and_cost_unknown_but_no_gain_or_xirr(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    hdfc = _inst_id(conn, HDFC)

    # Core: the lot records that neither the cost nor the purchase date is known.
    ledger = load_ledger(conn)
    lots = [lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == hdfc]
    assert len(lots) == 1
    assert lots[0].cost_known is False and lots[0].acquired_known is False
    assert lots[0].recorded_on == date(2026, 11, 30)
    assert lots[0].unrealized_gain(Decimal("18000")) is None

    with _client(cfg, conn) as client:
        hs = {h["isin"]: h for h in client.get("/api/holdings").json()}
        h = hs[HDFC]
        assert h["market_value"] == "18000.00"
        assert h["cost_basis"] is None
        assert h["avg_cost"] is None
        assert h["unrealized_gain"] is None and h["unrealized_gain_pct"] is None
        assert h["xirr_pct"] is None
        assert h["cost_known"] is False and h["acquired_known"] is False
        assert h["quality_reasons"] == ["cost_unknown", "purchase_date_unknown"]
        assert h["quality_note"]

        ov = client.get("/api/overview").json()
        assert ov["net_worth"] == "27750.00"
        assert ov["total_invested"] is None
        assert ov["total_gain"] is None and ov["total_gain_pct"] is None
        assert ov["xirr_pct"] is None
        assert ov["cost_unknown_count"] == 2
        assert ov["cost_unknown_value"] == "27750.00"
        assert "on cost" not in ov["lead_sentence"]
        assert all(a["cost_basis"] is None and a["unrealized_gain"] is None for a in ov["allocation_rows"])
        assert all(p["invested"] == "0.00" for p in ov["twr_series"])
        # Units with an unknown cost are not money put in this month.
        assert all(m["inflow"] == "0.00" for m in ov["monthly_cashflows"])

        lot = next(lot for lot in client.get("/api/lots").json() if lot["instrument_id"] == hdfc)
        assert lot["acq_date"] is None
        assert lot["recorded_on"] == STMT_END
        assert lot["remaining_cost"] is None and lot["unit_cost"] is None
        assert lot["unrealized_gain"] is None
        assert lot["term_status"] is None and lot["holding_days"] is None
        assert lot["market_value"] == "18000.00"
        assert lot["event_id"] == _active_event_id(conn, HDFC)

        det = client.get(f"/api/holdings/{hdfc}").json()
        assert det["holding"]["cost_basis"] is None
        assert det["lots"][0]["remaining_cost"] is None and det["lots"][0]["term_status"] is None
        ev = next(e for e in det["events"] if e["event_type"] == "OPENING_LOT")
        assert ev["cost_known"] is False and ev["acquired_known"] is False

        harvest = client.get(f"/api/gains/harvest?fy={FY}&pan_id={_pid(conn)}").json()
        assert harvest["gain_harvest_candidates"] == [] and harvest["loss_harvest_candidates"] == []

    mcp_h = {h["isin"]: h for h in _mcp(cfg, "get_holdings", {})}
    assert mcp_h[HDFC]["market_value"] == "18000.00"
    assert mcp_h[HDFC]["cost_basis"] is None and mcp_h[HDFC]["unrealized_gain"] is None
    assert mcp_h[HDFC]["xirr_pct"] is None
    assert mcp_h[HDFC]["quality_reasons"] == ["cost_unknown", "purchase_date_unknown"]
    mcp_lot = next(lot for lot in _mcp(cfg, "get_lots", {}) if lot["isin"] == HDFC)
    assert mcp_lot["acq_date"] is None and mcp_lot["remaining_cost"] is None
    assert mcp_lot["unrealized_gain"] is None and mcp_lot["tax_term"] is None
    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["net_worth"] == "27750.00"
    assert mcp_ov["total_invested"] is None and mcp_ov["unrealized_gain"] is None
    assert mcp_ov["xirr_pct"] is None
    assert mcp_ov["cost_unknown_count"] == 2
    conn.close()


def test_demat_cas_writes_explicit_flags_and_mf_total_cost_is_a_known_cost(tmp_path: Path) -> None:
    """MF rows with a real total_cost keep it as a known cost, but the purchase date is still unknown."""
    cfg, conn = _setup(tmp_path)
    funds = [
        {
            "name": "Example Flexi Cap Fund - Direct Plan - Growth",
            "isin": FUND,
            "type": "EQUITY",
            "balance": "100",
            "nav": "50",
            "value": "5000",
            "total_cost": "4000",
            "avg_cost": "40",
        },
        {
            "name": "Example Large Cap Fund - Direct Plan - Growth",
            "isin": FUND2,
            "type": "EQUITY",
            "balance": "10",
            "nav": "100",
            "value": "1000",
        },
    ]
    _import_cas(conn, cfg, _demat_cas([EQUITIES[0]], funds), b"%PDF-1.4 made-up demat cas mf")
    details = {
        r["isin"]: json.loads(r["detail"])
        for r in conn.execute(
            "SELECT i.isin, le.detail FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id"
        )
    }
    assert details[HDFC]["cost_known"] is False and details[HDFC]["acquired_known"] is False
    assert details[FUND]["cost_known"] is True and details[FUND]["acquired_known"] is False
    assert details[FUND2]["cost_known"] is False

    _price(conn, FUND, "52")
    _price(conn, FUND2, "110")
    _price(conn, HDFC, "1800")
    with _client(cfg, conn) as client:
        hs = {h["isin"]: h for h in client.get("/api/holdings").json()}
        f = hs[FUND]
        assert f["cost_basis"] == "4000.00" and f["unrealized_gain"] == "1200.00"
        assert f["cost_known"] is True and f["acquired_known"] is False
        assert f["quality_reasons"] == ["purchase_date_unknown"]
        assert f["xirr_pct"] is None  # XIRR needs the date the money went in
        assert hs[FUND2]["cost_basis"] is None

        lot = next(lot for lot in client.get("/api/lots").json() if lot["isin"] == FUND)
        assert lot["remaining_cost"] == "4000.00" and lot["unrealized_gain"] == "1200.00"
        assert lot["acq_date"] is None and lot["term_status"] is None

        ov = client.get("/api/overview").json()
        # Invested and gain cover only the fund with a known cost; XIRR none of these holdings.
        assert ov["total_invested"] == "4000.00"
        assert ov["total_gain"] == "1200.00"
        assert ov["cost_unknown_count"] == 2
        assert ov["xirr_excluded_count"] == 3
        assert ov["xirr_pct"] is None
    conn.close()


# --------------------------------------------------------------------------------------
# Done when: selling such a lot is listed as "needs cost" and not counted in tax totals
# --------------------------------------------------------------------------------------


def _sell_unknown_and_known(client: TestClient) -> None:
    # Sell 4 of the 10 HDFC shares whose cost is unknown, from the same demat account.
    _manual(
        client,
        account_institution="CDSL",
        account_external_id=DEMAT_EXT,
        kind="equity",
        isin=HDFC,
        name="HDFCBANK Ltd",
        event_type="SELL",
        trade_date="2026-12-05",
        quantity="4",
        price="1810",
        amount="7240.00",
    )
    # A sale with a known cost on another account: 112A LTCG of 10,000.
    for ev_type, d, amt in (("BUY", "2025-01-10", "30000.00"), ("SELL", "2026-12-05", "40000.00")):
        _manual(
            client,
            account_external_id="MANUAL-TEST",
            kind="equity",
            isin=TCS,
            name="TCS Ltd",
            event_type=ev_type,
            trade_date=d,
            quantity="10",
            price=str(Decimal(amt) / 10),
            amount=amt,
        )


def test_selling_unknown_cost_lot_is_needs_cost_and_left_out_of_totals(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    with _client(cfg, conn) as client:
        _sell_unknown_and_known(client)

        g = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
        assert [r["isin"] for r in g["rows"]] == [TCS]
        assert g["ltcg_112a_gain"] == "10000.00"
        assert g["stcg_111a_gain"] == "0.00"
        assert g["estimated_ltcg_112a_tax"] == "0.00"
        assert g["excluded_sales_count"] == 1
        assert len(g["incomplete_rows"]) == 1
        ir = g["incomplete_rows"][0]
        assert ir["isin"] == HDFC
        assert ir["status"] == "needs_cost_and_purchase_date"
        assert ir["quality_reasons"] == ["cost_unknown", "purchase_date_unknown"]
        assert ir["sale_consideration"] == "7240.00"
        assert ir["actual_cost"] is None and ir["acq_date"] is None
        assert ir["section"] is None and ir["term"] is None
        assert ir["event_id"] == _active_event_id(conn, HDFC)
        # The row carries the opening event so the Tax page can take the cost right there.
        assert ir["lot_event"]["id"] == ir["event_id"]
        assert ir["lot_event"]["event_type"] == "OPENING_LOT"
        assert ir["lot_event"]["quality_reasons"] == ["cost_unknown", "purchase_date_unknown"]

        # Filtering the listed rows never hides the count.
        g_mf = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}&bucket=mutual_funds").json()
        assert g_mf["incomplete_rows"] == [] and g_mf["excluded_sales_count"] == 1

        csv_r = client.get(f"/api/gains/schedule-112a.csv?fy={FY}&pan_id={_pid(conn)}")
        assert csv_r.status_code == 200
        assert csv_r.headers["x-chavanni-excluded-sales"] == "1"
        lines = csv_r.text.strip().splitlines()
        assert lines[0].endswith(",Status")
        tcs_line = next(line for line in lines if TCS in line)
        hdfc_line = next(line for line in lines if HDFC in line)
        assert tcs_line.endswith(",Complete") and ",10000.00," in tcs_line
        assert hdfc_line.endswith(",Needs cost and purchase date")
        cells = hdfc_line.split(",")
        assert cells[2] == "Unknown"  # acquired on/before 31 Jan 2018 is not known either
        assert cells[8] == "" and cells[9] == "" and cells[16] == ""  # no cost, no gain

    gains = realized_gains(load_ledger(conn), FY, PAN)
    assert gains.excluded_sales_count == 1 and not gains.totals_complete

    mcp_g = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": FY, "include_rows": True})
    assert mcp_g["ltcg_112a_gain"] == "10000.00"
    assert mcp_g["excluded_sales_count"] == 1 and mcp_g["totals_complete"] is False
    assert [r["isin"] for r in mcp_g["rows"]] == [TCS]
    assert [r["status"] for r in mcp_g["incomplete_rows"]] == ["needs_cost_and_purchase_date"]
    assert mcp_g["incomplete_rows"][0]["gain"] is None
    fam = _mcp(cfg, "get_realized_gains", {"fy": FY})
    assert fam["excluded_sales_count"] == 1 and len(fam["incomplete_rows"]) == 1
    conn.close()


# --------------------------------------------------------------------------------------
# Done when: entering the cost and date makes the normal figures appear
# --------------------------------------------------------------------------------------


def test_entering_cost_and_date_brings_back_normal_figures(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    hdfc = _inst_id(conn, HDFC)
    open_id = _active_event_id(conn, HDFC)
    with _client(cfg, conn) as client:
        _sell_unknown_and_known(client)
        rows_before = conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]

        r = client.patch(
            f"/api/events/{open_id}",
            json={"amount": "15000.00", "fees": "20.00", "acquired_on": "2024-06-03", "cost_known": True},
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["cost_known"] is True and body["acquired_known"] is True
        assert body["acquired_on"] == "2024-06-03"
        assert body["trade_date"] == STMT_END  # the statement date stays as recorded
        assert body["quantity"] == "10.0000"
        assert body["quality_reasons"] == []

        # Append-only: a reversal and a corrected row; the original row is untouched.
        assert conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == rows_before + 2
        orig = conn.execute("SELECT amount, trade_date FROM ledger_events WHERE id = ?", (open_id,)).fetchone()
        assert (orig["amount"], orig["trade_date"]) == ("17800", STMT_END)

        h = next(h for h in client.get("/api/holdings").json() if h["isin"] == HDFC)
        assert h["units"] == "6.0000"
        assert h["cost_basis"] == "9012.00"  # 15,020 x 6/10
        assert h["unrealized_gain"] == "1788.00"  # 6 x 1,800 - 9,012
        assert h["cost_known"] is True and h["acquired_known"] is True and h["quality_reasons"] == []
        assert h["xirr_pct"] is not None

        lot = next(lot for lot in client.get("/api/lots").json() if lot["instrument_id"] == hdfc)
        assert lot["acq_date"] == "2024-06-03"
        assert lot["term_status"] == "LTCG"
        assert lot["remaining_cost"] == "9000.00"

        g = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
        assert g["excluded_sales_count"] == 0 and g["incomplete_rows"] == []
        hdfc_row = next(r for r in g["rows"] if r["isin"] == HDFC)
        assert hdfc_row["acq_date"] == "2024-06-03"
        assert hdfc_row["cost_of_acquisition"] == "6008.00"  # 15,020 x 4/10
        assert hdfc_row["gain"] == "1232.00"
        assert hdfc_row["section"] == "112A"
        assert g["ltcg_112a_gain"] == "11232.00"

        ov = client.get("/api/overview").json()
        assert ov["cost_unknown_count"] == 1  # INFY still has no cost
        assert ov["total_invested"] == "9012.00"

        csv_text = client.get(f"/api/gains/schedule-112a.csv?fy={FY}&pan_id={_pid(conn)}").text
        assert "Needs cost" not in csv_text

    mcp_g = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": FY})
    assert mcp_g["excluded_sales_count"] == 0 and mcp_g["ltcg_112a_gain"] == "11232.00"
    conn.close()


def test_entering_cost_for_a_zero_cost_transfer_in(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _import_file(conn, cfg, (FIXTURES / "cdsl_udiff_sot_soh.csv").read_bytes(), "cdsl_udiff_sot_soh.csv")
    rel = "INE002A01018"
    _price(conn, rel, "2980")
    cr_id = _active_event_id(conn, rel, "TRANSFER_IN")
    with _client(cfg, conn) as client:
        h = next(h for h in client.get("/api/holdings").json() if h["isin"] == rel)
        assert h["cost_basis"] is None and h["quality_reasons"] == ["cost_unknown", "purchase_date_unknown"]
        r = client.patch(
            f"/api/events/{cr_id}",
            json={"amount": "25000.00", "acquired_on": "2023-03-15", "cost_known": True},
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text
        assert r.json()["price"] == "2500.00"  # derived from amount / quantity
        h = next(h for h in client.get("/api/holdings").json() if h["isin"] == rel)
        assert h["cost_basis"] == "12500.00"  # 5 of the 10 units are left
        assert h["unrealized_gain"] == "2400.00"
        lot = next(lot for lot in client.get("/api/lots").json() if lot["isin"] == rel)
        assert lot["acq_date"] == "2023-03-15" and lot["recorded_on"] == "2026-11-23"
    conn.close()


def test_edit_without_confirming_cost_keeps_it_unknown_and_rejects_bad_dates(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    open_id = _active_event_id(conn, HDFC)
    with _client(cfg, conn) as client:
        # Fixing the units is not confirming a cost.
        r = client.patch(f"/api/events/{open_id}", json={"quantity": "11"}, headers=ORIGIN)
        assert r.status_code == 200, r.text
        assert r.json()["cost_known"] is False and r.json()["acquired_known"] is False
        h = next(h for h in client.get("/api/holdings").json() if h["isin"] == HDFC)
        assert h["units"] == "11.0000" and h["cost_basis"] is None

        new_id = r.json()["id"]
        bad_after = client.patch(
            f"/api/events/{new_id}", json={"acquired_on": "2026-12-01", "cost_known": True}, headers=ORIGIN
        )
        assert bad_after.status_code == 400
        bad_fmt = client.patch(f"/api/events/{new_id}", json={"acquired_on": "03/06/2024"}, headers=ORIGIN)
        assert bad_fmt.status_code == 400
        sell_id = _manual(
            client,
            account_institution="CDSL",
            account_external_id=DEMAT_EXT,
            kind="equity",
            isin=HDFC,
            name="HDFCBANK Ltd",
            event_type="SELL",
            trade_date="2026-12-05",
            quantity="1",
            price="1810",
            amount="1810.00",
        )
        on_sell = client.patch(f"/api/events/{sell_id}", json={"acquired_on": "2024-01-01"}, headers=ORIGIN)
        assert on_sell.status_code == 400

        # Only the date entered: cost still unknown, purchase date now known.
        r2 = client.patch(f"/api/events/{new_id}", json={"acquired_on": "2024-06-03"}, headers=ORIGIN)
        assert r2.status_code == 200, r2.text
        assert r2.json()["cost_known"] is False and r2.json()["acquired_known"] is True
        lot = next(lot for lot in client.get("/api/lots").json() if lot["isin"] == HDFC)
        assert lot["acq_date"] == "2024-06-03" and lot["term_status"] == "LTCG"
        assert lot["remaining_cost"] is None and lot["quality_reasons"] == ["cost_unknown"]
    conn.close()


# --------------------------------------------------------------------------------------
# Done when: bonus lots, which really cost zero, are not marked unknown
# --------------------------------------------------------------------------------------


def test_bonus_lots_are_known_zero_cost(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    hdfc = _inst_id(conn, HDFC)
    with _client(cfg, conn) as client:
        # A bought lot with a known cost, plus a 1:1 bonus on both it and the unknown opening lot.
        tcs_buy = _manual(
            client,
            account_external_id="MANUAL-TEST",
            kind="equity",
            isin=TCS,
            name="TCS Ltd",
            event_type="BUY",
            trade_date="2025-01-10",
            quantity="10",
            price="3000",
            amount="30000.00",
        )
        assert tcs_buy > 0
        tcs = _inst_id(conn, TCS)
        _price(conn, TCS, "2000")
        for inst in (hdfc, tcs):
            r = client.post(
                "/api/corporate-actions",
                json={"instrument_id": inst, "action_kind": "BONUS", "ex_date": "2026-12-02", "ratio_num": "1", "ratio_den": "1"},
                headers=ORIGIN,
            )
            assert r.status_code == 200, r.text

        lots = client.get("/api/lots").json()
        bonus = [lot for lot in lots if lot["event_type"] == "BONUS"]
        assert len(bonus) == 2
        for lot in bonus:
            assert lot["cost_known"] is True and lot["acquired_known"] is True
            assert lot["quality_reasons"] == []
            assert lot["remaining_cost"] == "0.00"
            assert lot["acq_date"] == "2026-12-02"
            assert lot["event_id"] is None
        tcs_h = next(h for h in client.get("/api/holdings").json() if h["isin"] == TCS)
        assert tcs_h["cost_known"] is True and tcs_h["cost_basis"] == "30000.00"
        assert tcs_h["unrealized_gain"] == "10000.00"  # 20 x 2,000 - 30,000
        # The HDFC holding still has the opening lot with an unknown cost.
        hdfc_h = next(h for h in client.get("/api/holdings").json() if h["isin"] == HDFC)
        assert hdfc_h["cost_basis"] is None and hdfc_h["cost_unknown_units"] == "10.0000"
    conn.close()


def test_cdsl_bonus_credit_is_known_but_other_credits_are_not(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    udiff = (
        b'"BO ID","1208160012345678"\n"PAN","QQQQQ1111Q"\n"Period","01-11-2026 to 30-11-2026"\n\n'
        b'"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity","Current Balance","Counter Party BO ID","Description"\n'
        b'"20-11-2026","","INE009A01021","INFOSYS LTD EQ","CR","5.000","5.000","","Bonus Allotment"\n'
        b'"21-11-2026","2026218","INE002A01018","RELIANCE INDUSTRIES LTD EQ","CR","10.000","10.000","1208160000000000","Off Market Transfer"\n'
    )
    _import_file(conn, cfg, udiff, "cdsl_bonus.csv")
    by_isin = {
        r["isin"]: json.loads(r["detail"])
        for r in conn.execute(
            "SELECT i.isin, le.detail FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id"
        )
    }
    assert by_isin[INFY]["cost_known"] is True and by_isin[INFY]["acquired_known"] is True
    assert by_isin["INE002A01018"]["cost_known"] is False
    lots = {ledger_lot.instrument_id: ledger_lot for ledger_lot in replay_lots(load_ledger(conn)).open_lots}
    assert lots[_inst_id(conn, INFY)].cost_known is True
    assert lots[_inst_id(conn, "INE002A01018")].cost_known is False
    conn.close()


# --------------------------------------------------------------------------------------
# Zero-cost CDSL transfers in
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fixture", "amount"),
    [("cdsl_udiff_sot_soh.csv", "0"), ("cdsl_dpc9_multicolumn.dpc9", "29505.00")],
    ids=["udiff-zero-cost", "dpc9-with-rate"],
)
def test_cdsl_transfers_in_have_unknown_cost_and_date(tmp_path: Path, fixture: str, amount: str) -> None:
    cfg, conn = _setup(tmp_path)
    _import_file(conn, cfg, (FIXTURES / fixture).read_bytes(), fixture)
    rows = conn.execute(
        "SELECT event_type, amount, detail FROM ledger_events WHERE event_type = 'TRANSFER_IN'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["amount"] == amount
    d = json.loads(rows[0]["detail"])
    # The DPC9 row carries a rate (2950.50), which is still not the holder's cost.
    assert d["cost_known"] is False and d["acquired_known"] is False
    ledger = load_ledger(conn)
    lots = replay_lots(ledger).open_lots
    assert lots
    for lot in lots:
        assert lot.cost_known is False and lot.acquired_known is False
    conn.close()


def test_twr_of_zero_cost_transfers_is_not_a_made_up_gain(tmp_path: Path) -> None:
    """A CDSL credit at zero cost is valued at market for TWR, so a flat price gives a flat TWR."""
    cfg, conn = _setup(tmp_path)
    _import_file(conn, cfg, (FIXTURES / "cdsl_udiff_sot_soh.csv").read_bytes(), "cdsl_udiff_sot_soh.csv")
    rel = "INE002A01018"
    for d in ("2026-11-20", "2026-11-23", "2026-11-24", "2026-12-09"):
        _price(conn, rel, "2980", d)
    with _client(cfg, conn) as client:
        ov = client.get("/api/overview?period=1M").json()
        assert ov["twr_pct"] == "0.0"
        assert ov["xirr_pct"] is None
    conn.close()


# --------------------------------------------------------------------------------------
# Tax helpers that would otherwise run on a made-up date or cost
# --------------------------------------------------------------------------------------


def test_harvest_and_ltcg_alerts_skip_unknown_lots(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with write_tx(conn):
        conn.execute("INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test', 1, '2026-01-01')", (PAN,))
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES ('demat', 'CDSL', 'X1', ?, '2026-01-01')",
            (PAN,),
        ).lastrowid
        inst = conn.execute("INSERT INTO instruments (kind, isin, name) VALUES ('equity', ?, 'HDFCBANK Ltd')", (HDFC,)).lastrowid
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) VALUES (?, '1990-01-01', 'equity_oriented', 'test')",
            (inst,),
        )
        # Statement date 31 Dec 2025: its "anniversary" is 22 days away, but that is not a purchase date.
        conn.execute(
            """
            INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                                       source_kind, dedup_key, detail, created_at)
            VALUES ('OPENING_LOT', ?, ?, '2025-12-31', '10', '1000', '10000', '0', 'cas_cdsl', 'o1',
                    '{"opening_balance_only": true, "demat_opening_balance": true, "cost_known": false, "acquired_known": false}', '2026-01-01')
            """,
            (acc, inst),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-09', 'nse_bhavcopy', '1500')",
            (inst,),
        )
    ledger = load_ledger(conn)
    assert has_approaching_ltcg_lot(ledger, pan=PAN) == []
    harvest = tax_harvesting(ledger, FY, PAN)
    assert harvest.gain_harvest_candidates == [] and harvest.loss_harvest_candidates == []
    hs = compute_holdings(ledger, pan=PAN)
    assert hs[0].cost_basis is None and hs[0].unrealized_gain is None and hs[0].xirr_pct is None
    conn.close()


def test_undo_restores_a_user_entered_cost(tmp_path: Path) -> None:
    """Issue #11 still holds: undoing an import that superseded an edited opening balance restores the edit."""
    cfg, conn = _demat_with_prices(tmp_path)
    infy_open = _active_event_id(conn, INFY)
    edit_event(conn, infy_open, amount="6000.00", acquired_on="2023-04-03", cost_known=True)
    demat_acc = int(conn.execute("SELECT id FROM accounts WHERE external_id = ?", (DEMAT_EXT,)).fetchone()["id"])

    zerodha = (
        b"symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
        b"INFY,INE009A01021,2026-01-11,NSE,EQ,buy,5,1500.00,Z-2\n"
    )
    prev = preview_import(conn, zerodha, "z.csv")
    res = commit_import(
        conn, cfg, prev, zerodha, account_overrides={prev.unconfirmed_accounts[0].account_key: demat_acc}
    )
    undo = reverse_import(conn, res.import_file_id)
    assert undo.restored_events == 1
    lot = next(
        lot for lot in replay_lots(load_ledger(conn)).open_lots if lot.instrument_id == _inst_id(conn, INFY)
    )
    assert lot.cost_known is True and lot.acquired_known is True
    assert lot.acq_date == date(2023, 4, 3)
    assert lot.remaining_cost == Decimal("6000.00")
    conn.close()


# --------------------------------------------------------------------------------------
# Review fixes: headroom, old duplicate rows, allocation totals, PATCH validation
# --------------------------------------------------------------------------------------


def test_112a_headroom_is_unknown_while_sales_are_left_out(tmp_path: Path) -> None:
    """A left-out sale may hold a gain, so the tax-free room is never stated as a figure (never understate tax)."""
    cfg, conn = _demat_with_prices(tmp_path)
    with _client(cfg, conn) as client:
        _sell_unknown_and_known(client)
        # A long-term TCS lot with a known cost and an unrealized gain: a gain-harvesting candidate
        # once the room is known. Its own account, so the TCS sale above doesn't consume it.
        _manual(
            client,
            account_external_id="MANUAL-HOLD",
            kind="equity",
            isin=TCS,
            name="TCS Ltd",
            event_type="BUY",
            trade_date="2024-01-10",
            quantity="5",
            price="3000",
            amount="15000.00",
        )
        _price(conn, TCS, "4000")
        pid = _pid(conn)

        g = client.get(f"/api/gains?fy={FY}&pan_id={pid}").json()
        assert g["excluded_sales_count"] == 1 and g["totals_complete"] is False
        assert g["ltcg_112a_headroom"] is None

        h = client.get(f"/api/gains/harvest?fy={FY}&pan_id={pid}").json()
        assert h["ltcg_112a_headroom"] is None
        assert h["excluded_sales_count"] == 1 and h["totals_complete"] is False
        assert h["gain_harvest_candidates"] == []

        notes = client.get(f"/api/overview?pan_id={pid}").json()["risk_notes"]
        keys = [n["note_key"] for n in notes]
        assert not any(k.startswith("tax:headroom:") for k in keys)
        unknown = next(n for n in notes if n["note_key"].startswith("tax:headroom_unknown:"))
        assert "1 sale" in unknown["body"] and "unknown" in unknown["body"]
        assert "₹" not in unknown["body"]

        for args in ({"pan": PAN, "fy": FY}, {"fy": FY}):
            mh = _mcp(cfg, "get_tax_harvesting", args)
            assert mh["ltcg_112a_headroom"] is None and mh["excluded_sales_count"] == 1
            assert mh["totals_complete"] is False and "headroom_note" in mh
            assert mh["gain_candidates"] == []
            mg = _mcp(cfg, "get_realized_gains", args)
            assert mg["ltcg_112a_headroom"] is None and "headroom_note" in mg

        # Entering the cost and date brings the figure back: 1,25,000 less the 10,000 TCS gain and
        # the HDFC gain of 7,240 - 4/10 x 15,000 = 1,240.
        r = client.patch(
            f"/api/events/{_active_event_id(conn, HDFC)}",
            json={"amount": "15000.00", "cost_known": True, "acquired_on": "2020-06-01"},
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text
        g = client.get(f"/api/gains?fy={FY}&pan_id={pid}").json()
        assert g["totals_complete"] is True and g["ltcg_112a_headroom"] == "113760.00"
        h = client.get(f"/api/gains/harvest?fy={FY}&pan_id={pid}").json()
        assert h["ltcg_112a_headroom"] == "113760.00" and h["excluded_sales_count"] == 0
        # Both long-term lots with a gain: TCS, and the 6 HDFC shares now bought in 2020 at 1,500.
        assert sorted(c["isin"] for c in h["gain_harvest_candidates"]) == sorted([TCS, HDFC])
        keys = [n["note_key"] for n in client.get(f"/api/overview?pan_id={pid}").json()["risk_notes"]]
        assert any(k.startswith("tax:headroom:") for k in keys)
        assert not any(k.startswith("tax:headroom_unknown:") for k in keys)
    assert _mcp(cfg, "get_tax_harvesting", {"pan": PAN, "fy": FY})["ltcg_112a_headroom"] == "113760.00"
    conn.close()


def test_overview_allocation_adds_up_to_invested_and_says_what_is_left_out(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    with _client(cfg, conn) as client:
        _manual(
            client,
            account_external_id="MANUAL-TEST",
            kind="equity",
            isin=TCS,
            name="TCS Ltd",
            event_type="BUY",
            trade_date="2025-01-10",
            quantity="10",
            price="3000",
            amount="30000.00",
        )
        _price(conn, TCS, "3500")
        ov = client.get("/api/overview").json()
        assert ov["total_invested"] == "30000.00" and ov["cost_unknown_count"] == 2
        rows = ov["allocation_rows"]
        assert sum(Decimal(r["cost_basis"]) for r in rows if r["cost_basis"] is not None) == Decimal("30000")
        stocks = next(r for r in rows if r["cost_unknown_count"])
        # The bucket keeps its known cost and gain and says how much it leaves out.
        assert stocks["cost_basis"] == "30000.00" and stocks["unrealized_gain"] == "5000.00"
        assert stocks["cost_unknown_count"] == 2
        assert stocks["cost_unknown_value"] == "27750.00"  # 10 x 1,800 + 5 x 1,950
        assert stocks["market_value"] == "62750.00"
    conn.close()


def test_patch_rejects_unsafe_or_unclear_cost_and_date_edits(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    hdfc_open = _active_event_id(conn, HDFC)
    with _client(cfg, conn) as client:

        def patch_(body: dict[str, Any]) -> Any:
            return client.patch(f"/api/events/{_active_event_id(conn, HDFC)}", json=body, headers=ORIGIN)

        # Saying "known" without an amount would turn the statement's market value into a cost.
        r = patch_({"cost_known": True})
        assert r.status_code == 400 and "amount" in r.json()["detail"]
        # Only real JSON booleans.
        assert patch_({"cost_known": "yes", "amount": "15000"}).status_code == 422
        assert patch_({"cost_known": 1, "amount": "15000"}).status_code == 422
        # Clear messages that name the field sent.
        r = patch_({"amount": "-5"})
        assert r.status_code == 400 and r.json()["detail"] == "The amount can't be negative."
        r = patch_({"amount": "1,20,000", "cost_known": True})
        assert r.status_code == 400 and "without commas" in r.json()["detail"]
        assert _active_event_id(conn, HDFC) == hdfc_open  # nothing was written

        assert patch_({"amount": "15000", "cost_known": True, "acquired_on": "2020-01-15"}).status_code == 200
        # A later edit can't move the recorded date before the purchase date entered earlier.
        r = patch_({"trade_date": "2019-01-01"})
        assert r.status_code == 400 and "2020-01-15" in r.json()["detail"]
        assert patch_({"trade_date": "2019-01-01", "acquired_on": "2018-05-02"}).status_code == 200
        ev = load_ledger(conn).events
        cur = next(e for e in ev if e.id == _active_event_id(conn, HDFC))
        assert cur.trade_date == date(2019, 1, 1) and cur.detail["original_acq_date"] == "2018-05-02"
        assert cur.detail["cost_known"] is True and cur.amount == Decimal("15000")
    conn.close()


def test_demat_cas_etf_under_mutual_funds_uses_positive_total_cost(tmp_path: Path) -> None:
    """An ETF listed under mutual funds keeps a positive statement total_cost as a known cost."""
    cfg, conn = _setup(tmp_path)
    etf_cost = "INF999Z01ET1"
    etf_no_cost = "INF999Z01ET2"
    funds = [
        {
            "name": "Example Nifty 50 ETF - Direct Plan - Growth",
            "isin": etf_cost,
            "type": "EQUITY",
            "balance": "100",
            "nav": "50",
            "value": "5000",
            "total_cost": "4000",
            "avg_cost": "40",
        },
        {
            "name": "Example Gold ETF - Direct Plan - Growth",
            "isin": etf_no_cost,
            "type": "EQUITY",
            "balance": "100",
            "nav": "50",
            "value": "5000",
        },
    ]
    _import_cas(conn, cfg, _demat_cas([EQUITIES[0]], funds), b"%PDF-1.4 made-up demat cas etf under mf")
    rows = {
        r["isin"]: r
        for r in conn.execute(
            "SELECT i.isin, i.kind, le.amount, le.detail FROM ledger_events le "
            "JOIN instruments i ON i.id = le.instrument_id"
        )
    }
    known = rows[etf_cost]
    assert known["kind"] == "etf"
    assert known["amount"] == "4000"
    known_detail = json.loads(known["detail"])
    assert known_detail["cost_known"] is True and known_detail["acquired_known"] is False

    unknown = rows[etf_no_cost]
    assert unknown["kind"] == "etf"
    assert unknown["amount"] == "5000"
    unknown_detail = json.loads(unknown["detail"])
    assert unknown_detail["cost_known"] is False and unknown_detail["acquired_known"] is False

    conn.close()


def test_patch_rejects_non_finite_numbers_with_their_own_message(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    open_id = _active_event_id(conn, HDFC)
    with _client(cfg, conn) as client:
        before = conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
        for field in ("amount", "quantity", "price", "fees"):
            for raw in ("NaN", "nan", "Infinity", "-Infinity", "inf"):
                r = client.patch(f"/api/events/{open_id}", json={field: raw}, headers=ORIGIN)
                assert r.status_code == 400, (field, raw, r.text)
                assert r.json()["detail"] == f"The {field} must be a finite number."
        assert _active_event_id(conn, HDFC) == open_id
        assert conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == before
    conn.close()


def test_patch_rejects_exponent_notation_and_stores_plain_decimal(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    open_id = _active_event_id(conn, HDFC)
    with _client(cfg, conn) as client:
        before = conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
        for field in ("amount", "quantity", "price", "fees"):
            for raw in ("1e5", "1E+5", "1.5e3"):
                r = client.patch(f"/api/events/{open_id}", json={field: raw}, headers=ORIGIN)
                assert r.status_code == 400, (field, raw, r.text)
                assert r.json()["detail"] == (
                    f"Write the {field} in plain decimal notation, e.g. 120000.50, not an exponent."
                )
        assert _active_event_id(conn, HDFC) == open_id
        assert conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == before

        r = client.patch(f"/api/events/{open_id}", json={"amount": "100000"}, headers=ORIGIN)
        assert r.status_code == 200, r.text
        new_id = r.json()["id"]
        row = conn.execute(
            "SELECT quantity, price, amount, fees FROM ledger_events WHERE id = ?", (new_id,)
        ).fetchone()
        assert row["amount"] == "100000"
        assert all("e" not in str(row[k]).lower() for k in ("quantity", "price", "amount", "fees"))
    conn.close()


def test_patch_rejects_future_trade_date_using_ist_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    open_id = _active_event_id(conn, HDFC)
    # 18:29 UTC on 10 Dec is 23:59 IST on 10 Dec, so 11 Dec is still in the future.
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 10, 18, 29, tzinfo=UTC))
    with _client(cfg, conn) as client:
        before = conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
        r = client.patch(f"/api/events/{open_id}", json={"trade_date": "2026-12-11"}, headers=ORIGIN)
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "The trade date can't be after today."
        assert _active_event_id(conn, HDFC) == open_id
        assert conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == before

        # 18:31 UTC on 10 Dec is 00:01 IST on 11 Dec, so 11 Dec is today; 12 Dec is in the future.
        monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 10, 18, 31, tzinfo=UTC))
        r = client.patch(f"/api/events/{open_id}", json={"trade_date": "2026-12-11"}, headers=ORIGIN)
        assert r.status_code == 200, r.text
        assert r.json()["trade_date"] == "2026-12-11"
        new_id = r.json()["id"]
        r = client.patch(f"/api/events/{new_id}", json={"trade_date": "2026-12-12"}, headers=ORIGIN)
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "The trade date can't be after today."
    conn.close()


def test_patch_quantity_only_recomputes_price(tmp_path: Path) -> None:
    cfg, conn = _demat_with_prices(tmp_path)
    open_id = _active_event_id(conn, HDFC)
    with _client(cfg, conn) as client:
        r = client.patch(f"/api/events/{open_id}", json={"quantity": "5"}, headers=ORIGIN)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["quantity"] == "5.0000"
        assert body["amount"] == "17800.00"
        assert body["price"] == "3560.00"
        assert Decimal(body["quantity"]) * Decimal(body["price"]) == Decimal(body["amount"])
        assert body["cost_known"] is False

        row = conn.execute(
            "SELECT quantity, price, amount FROM ledger_events WHERE id = ?", (body["id"],)
        ).fetchone()
        assert Decimal(row["quantity"]) * Decimal(row["price"]) == Decimal(row["amount"])
        assert conn.execute(
            "SELECT COUNT(*) FROM ledger_events WHERE event_type = 'REVERSAL' AND related_event_id = ?",
            (open_id,),
        ).fetchone()[0] == 1
    conn.close()


@pytest.mark.parametrize("dataset", ["seed-demo", "cdsl-fixtures"])
def test_unaffected_api_and_mcp_outputs_match_main(tmp_path: Path, dataset: str) -> None:
    """Hashes of the complete response bodies captured on main (b4b0018)."""
    from hashlib import sha256

    from chavanni.core.seed_demo import seed_demo_data

    cfg, conn = _setup(tmp_path)
    if dataset == "seed-demo":
        seed_demo_data(conn)
    else:
        for fixture in ("cdsl_udiff_sot_soh.csv", "cdsl_dpc9_multicolumn.dpc9"):
            _import_file(conn, cfg, (FIXTURES / fixture).read_bytes(), fixture)
    pan = conn.execute("SELECT pan FROM pans ORDER BY pan LIMIT 1").fetchone()[0]
    pid = pan_ids(conn)[pan]
    outputs = {}
    with _client(cfg, conn) as client:
        for route in ("holdings", "lots"):
            for bucket, pan_id in (("all", None), ("equity", pid)):
                params = {"bucket": bucket}
                if pan_id is not None:
                    params["pan_id"] = pan_id
                response = client.get(f"/api/{route}", params=params)
                assert response.status_code == 200, response.text
                outputs[f"api/{route}/{bucket}"] = sha256(response.content).hexdigest()
    for tool in ("get_holdings", "get_lots", "get_overview"):
        for bucket, scoped_pan, as_of in (("all", None, TODAY), ("equity", pan, date(2026, 11, 30))):
            output = _mcp(cfg, tool, {"pan": scoped_pan, "bucket": bucket, "as_of": as_of.isoformat()})
            outputs[f"mcp/{tool}/{bucket}"] = sha256(json.dumps(output).encode()).hexdigest()
    conn.close()
    main_outputs = {
        "seed-demo": {
            "api/holdings/all": "c0c45295b73d86a19c01736be87e247e0b5d67fd27f680088aaf98cee3b0cf85",
            "api/holdings/equity": "f2bf341beaa90444c10bc0615549fbc53fc5453e89e269937373baf992449ad8",
            "api/lots/all": "d5f1a84cd8f7bc457a11eea3bee91f9758ae48f18729adf2062b8187530fcc66",
            "api/lots/equity": "7eb19d97c1f907a4cc8b9e489a538c4b93d64df4ee660dedb784a9bcdac033ac",
            "mcp/get_holdings/all": "79669607734d0c19b6c4850b6314d2564b708f1b92469efdd9aab88203818504",
            "mcp/get_holdings/equity": "00c63fefb38351b2cf8ca8d202a97f6d549e887bb601709e565c6f5d30a1b973",
            "mcp/get_lots/all": "b8ae444b8ff17e87937e315993941613f3678f3db9992c0646824937919cb588",
            "mcp/get_lots/equity": "d0a9c0b2f6f28ccfbcce8f2392418e2f57f80a80211a4210146c71de065a0ba1",
            "mcp/get_overview/all": "8d7163c83f60cfc11fa472ae2405c371d5a5adc275725491b201acde020b4dd7",
            "mcp/get_overview/equity": "70a647977c632719f16f633e5306d8eb3fc65ce7eb760e642b95086ff4d5bc7d",
        },
        "cdsl-fixtures": {
            "api/holdings/all": "4ff3bd6cc220410203ee9e910303bcc1d799d4b4f6a1b52de398726cdd04b8fa",
            "api/holdings/equity": "4ff3bd6cc220410203ee9e910303bcc1d799d4b4f6a1b52de398726cdd04b8fa",
            "api/lots/all": "1ea49c7b9a9dd3d692467889f744dd99ccfcc156f34a606cc272e3a283533bce",
            "api/lots/equity": "1ea49c7b9a9dd3d692467889f744dd99ccfcc156f34a606cc272e3a283533bce",
            "mcp/get_holdings/all": "96558cfe58065cea40a2bf0f0032c3fc90ddddd768c3244f7ce14f7fbfcc7e06",
            "mcp/get_holdings/equity": "96558cfe58065cea40a2bf0f0032c3fc90ddddd768c3244f7ce14f7fbfcc7e06",
            "mcp/get_lots/all": "7f8c299a09a7df5144f4dd3f7a0868c23e413227ba577a7fb9990de56bf663c3",
            "mcp/get_lots/equity": "7f8c299a09a7df5144f4dd3f7a0868c23e413227ba577a7fb9990de56bf663c3",
            "mcp/get_overview/all": "4078f6a5bf3b7b3f5c73aaf8592339f6674c23c461e777157ee57640d022c6f9",
            "mcp/get_overview/equity": "a195a90c82f51dd8650bee79cc980ac076556acfc6e0617667694a290694a0e2",
        },
    }
    assert outputs == main_outputs[dataset]


@pytest.mark.parametrize("txn_type", ["GIFT_IN", "TRANSMISSION_IN"])
def test_zero_cost_cas_gift_and_transmission_are_unknown(tmp_path: Path, txn_type: str) -> None:
    cfg, conn = _setup(tmp_path)
    cas = {
        "file_type": "CAMS",
        "cas_type": "DETAILED",
        "statement_period": {"from": "2026-11-01", "to": STMT_END},
        "folios": [
            {
                "folio": "123/45",
                "amc": "Example Mutual Fund",
                "PAN": PAN,
                "schemes": [{
                    "scheme": "Example Flexi Cap Direct Growth",
                    "isin": FUND,
                    "type": "EQUITY",
                    "close": "10",
                    "transactions": [{
                        "date": "2026-11-12",
                        "type": txn_type,
                        "description": "Transfer credit",
                        "units": "10",
                        "nav": "80",
                        "amount": "0",
                        "balance": "10",
                    }],
                }],
            },
        ],
    }
    _import_cas(conn, cfg, cas, b"%PDF-1.4 made-up transfer credit")
    event = load_ledger(conn).events[0]
    assert event.event_type == "TRANSFER_IN"
    assert event.detail["cost_known"] is False and event.detail["acquired_known"] is False
    lot, = replay_lots(load_ledger(conn)).open_lots
    assert lot.remaining_units == Decimal("10")
    assert lot.cost_known is False and lot.acquired_known is False
    conn.close()
