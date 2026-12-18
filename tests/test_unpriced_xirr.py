"""Holdings without a price make portfolio XIRR too low (#111).

An instrument with units but no price is left out of XIRR and TWR with reason `price_missing`
and a count; adding a price brings it back. All PANs, names and prices here are made up.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.returns import returns_left_out
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
TODAY = date(2026, 12, 10)
ORIGIN = {"Origin": "https://localhost"}
TCS = "INE467B01029"
INFY = "INE009A01021"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection, TestClient]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, conn, client


def _mcp(cfg: Config, tool: str, args: dict[str, Any]) -> Any:
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    return sc.get("result", sc)


def _manual(client: TestClient, **overrides: object) -> None:
    body: dict[str, object] = {
        "pan": PAN,
        "account_institution": "Manual",
        "account_external_id": "MANUAL-1",
        "kind": "equity",
        "isin": TCS,
        "ticker": "TCS",
        "name": "Tata Consultancy",
        "event_type": "BUY",
        "trade_date": "2025-01-10",
        "quantity": "10",
        "price": "100",
        "amount": "1000.00",
        "fees": "0",
    }
    body.update(overrides)
    r = client.post("/api/manual-events", json=body, headers=ORIGIN)
    assert r.status_code == 200, r.text


def _inst_id(conn: sqlite3.Connection, isin: str) -> int:
    return int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()["id"])


def _price(conn: sqlite3.Connection, isin: str, px: str, on: date = date(2026, 12, 9)) -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', ?)",
            (_inst_id(conn, isin), on.isoformat(), px),
        )


def _two_holdings_one_unpriced(client: TestClient) -> None:
    _manual(client)  # TCS, known cost and date
    _manual(
        client,
        isin=INFY,
        ticker="INFY",
        name="Infosys Ltd",
        quantity="5",
        price="100",
        amount="500.00",
    )


def test_unpriced_holding_is_left_out_of_xirr_and_twr_with_reason_and_count(tmp_path: Path) -> None:
    cfg, conn, client = _setup(tmp_path)
    with client:
        _two_holdings_one_unpriced(client)
        _price(conn, TCS, "120")  # INFY has no price

        # By hand: TCS alone, 1000 on 2025-01-10 and 1200 on 2026-12-10 over 699 days = 10.0 % p.a.
        expected = round(((1.2 ** (365 / 699)) - 1) * 100, 1)
        assert expected == 10.0

        ov = client.get("/api/overview?period=ALL").json()
        assert (ov["xirr_pct"], ov["xirr_annualised"]) == ("10.0", True)
        assert ov["xirr_excluded_count"] == 1
        assert ov["twr_excluded_count"] == 1
        assert ov["returns_left_out"] == [
            {
                "code": "price_missing",
                "label": "a holding has no known price",
                "count": 1,
                "twr": True,
            }
        ]
        # The totals are the priced holding alone, not a loss from adding the unpriced one's flows.
        assert ov["net_worth"] == "1200.00"
        assert ov["unpriced_count"] == 1
        assert ov["xirr_quality"]["state"] == "incomplete"
        xirr_reason = next(r for r in ov["xirr_quality"]["reasons"] if r["code"] == "price_missing")
        assert xirr_reason["count"] == 1 and xirr_reason["value"] is None
        assert xirr_reason["value_unknown"] is True
        assert ov["twr_quality"]["state"] == "incomplete"
        assert any(r["code"] == "price_missing" for r in ov["twr_quality"]["reasons"])
        assert ov["net_worth_quality"]["state"] == "incomplete"
        assert any(r["code"] == "price_missing" for r in ov["net_worth_quality"]["reasons"])

        hs = {h["isin"]: h for h in client.get("/api/holdings").json()}
        assert hs[TCS]["xirr_pct"] == "10.0"
        assert hs[TCS]["xirr_left_out_reasons"] == []
        assert hs[TCS]["quality"]["state"] == "exact"
        infy = hs[INFY]
        assert infy["market_value"] is None
        assert infy["xirr_pct"] is None
        assert infy["xirr_left_out_reasons"] == ["price_missing"]
        assert infy["xirr_note"] == "Left out of returns: a holding has no known price."
        assert infy["quality"]["state"] == "unknown"
        reason = next(r for r in infy["quality"]["reasons"] if r["code"] == "price_missing")
        assert reason["value"] is None and reason["value_unknown"] is True

        # The core rule has the same answer, for both the holding and the return scope.
        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        left = returns_left_out(ledger, rep, pan=PAN)
        assert left.reasons == {_inst_id(conn, INFY): ("price_missing",)}
        assert left.twr_ids == {_inst_id(conn, INFY)}

        # MCP returns the same facts and states as the Web API.
        mcp_ov = _mcp(cfg, "get_overview", {"pan": PAN})
        for key in (
            "xirr_pct",
            "xirr_excluded_count",
            "twr_excluded_count",
            "returns_left_out",
            "xirr_quality",
            "twr_quality",
            "net_worth_quality",
        ):
            assert mcp_ov[key] == ov[key], key
        mcp_h = {h["isin"]: h for h in _mcp(cfg, "get_holdings", {"pan": PAN})}
        for isin in (TCS, INFY):
            assert mcp_h[isin]["xirr_left_out_reasons"] == hs[isin]["xirr_left_out_reasons"]
            assert mcp_h[isin]["xirr_note"] == hs[isin]["xirr_note"]
            assert mcp_h[isin]["quality"] == hs[isin]["quality"]

        # Adding a price brings the instrument back into both returns.
        _price(conn, INFY, "110")
        ov2 = client.get("/api/overview?period=ALL").json()
        assert ov2["xirr_excluded_count"] == 0
        assert ov2["twr_excluded_count"] == 0
        assert ov2["returns_left_out"] == []
        assert ov2["xirr_pct"] is not None and ov2["xirr_pct"] != "10.0"
        assert ov2["xirr_quality"]["state"] == "exact"
        assert ov2["twr_quality"]["state"] == "exact"
        assert ov2["net_worth"] == "1750.00"
        hs2 = {h["isin"]: h for h in client.get("/api/holdings").json()}
        assert hs2[INFY]["market_value"] == "550.00"
        assert hs2[INFY]["xirr_pct"] is not None
        assert hs2[INFY]["xirr_left_out_reasons"] == []
        assert hs2[INFY]["quality"]["state"] == "exact"
        mcp_ov2 = _mcp(cfg, "get_overview", {"pan": PAN})
        for key in ("xirr_pct", "xirr_excluded_count", "twr_excluded_count", "returns_left_out"):
            assert mcp_ov2[key] == ov2[key], key
    conn.close()


def test_all_priced_portfolios_keep_the_same_returns(tmp_path: Path) -> None:
    cfg, conn, client = _setup(tmp_path)
    with client:
        _manual(client)
        _price(conn, TCS, "120")
        # By hand: TCS alone, 10.0 % p.a.; nothing is left out.
        ov = client.get("/api/overview?period=ALL").json()
        assert (ov["xirr_pct"], ov["twr_pct"]) == ("10.0", "10.0")
        assert ov["xirr_excluded_count"] == 0 and ov["twr_excluded_count"] == 0
        assert ov["returns_left_out"] == []
        assert ov["xirr_quality"]["state"] == "exact"
        ledger = load_ledger(conn)
        rep = replay_lots(ledger)
        assert returns_left_out(ledger, rep, pan=PAN).reasons == {}
    conn.close()


def _month_end_dates(start: date, end: date) -> list[date]:
    out = []
    cur = date(start.year, start.month, 1)
    while cur <= end:
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_end = nxt - timedelta(days=1)
        if start < month_end < end:
            out.append(month_end)
        cur = nxt
    return out


def test_twr_with_a_price_missing_on_some_dates_does_not_show_a_gain_or_loss(tmp_path: Path) -> None:
    """A missing price on some sample dates must carry the last known value, not fall back to cost."""
    series: dict[str, list[tuple[date, str]]] = {}
    for name in ("complete", "gapped"):
        cfg, conn, client = _setup(tmp_path / name)
        with client:
            _manual(client)  # 10 @ 100 on 2025-01-10
            # The price rises to 150 on 2026-01-05 and stays there.
            rows = [(date(2026, 1, 5), "150"), (date(2026, 12, 9), "150")]
            if name == "complete":
                rows += [(d, "150") for d in _month_end_dates(date(2026, 1, 5), date(2026, 12, 9))]
            for on, px in sorted(rows):
                _price(conn, TCS, px, on=on)
            ov = client.get("/api/overview?period=ALL").json()
            series[name] = ov["twr_series"]
            if name == "gapped":
                # No phantom loss in the months with no stored price.
                vals = [Decimal(p["twr_pct"]) for p in ov["twr_series"]]
                assert all(v >= 0 for v in vals), vals
                # The point after the first price is the only real move; later months stay flat.
                after = [p for p in ov["twr_series"] if p["as_of"] > "2026-01-05"]
                assert all(Decimal(p["portfolio_value"]) == Decimal("1500.00") for p in after)
                assert len({p["twr_pct"] for p in after}) == 1
        conn.close()
    assert series["gapped"] == series["complete"]
