"""Review A notes for PR #162: screen rounding, same-day notes and the footer date."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ca_world import PAN_A, World
from chavanni.core import clock
from chavanni.mcp.server import create_mcp_server


def _payload(res: object) -> dict:
    sc = getattr(res, "structured_content", None)
    return sc.get("result", sc) if isinstance(sc, dict) else res


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def test_money_rounds_through_to_paisa_on_web_and_mcp(tmp_path: Path) -> None:
    world = World(tmp_path)
    try:
        inst = world.instrument(kind="mutual_fund", name="Rounding Fund", isin="INF000A01048")
        world.event(world.acc_a, inst, "BUY", "2026-01-10", "100.5", "10000")
        world.price(inst, "150.01", on="2026-12-09")
        # 100.5 x 150.01 = 15076.005 -> half up 15076.01; gain 5076.005 -> 5076.01.
        pid = world.pan_id(PAN_A)
        client = world.client()
        holdings = client.get(f"/api/holdings?pan_id={pid}").json()
        assert holdings[0]["market_value"] == "15076.01"
        assert holdings[0]["unrealized_gain"] == "5076.01"
        overview = client.get(f"/api/overview?pan_id={pid}").json()
        assert overview["net_worth"] == "15076.01"
        assert overview["total_gain"] == "5076.01"
        detail = client.get(f"/api/holdings/{inst}?pan_id={pid}").json()
        assert detail["holding"]["market_value"] == "15076.01"
        assert detail["holding"]["unrealized_gain"] == "5076.01"

        mcp = create_mcp_server(world.cfg)
        mh = _payload(asyncio.run(mcp.call_tool("get_holdings", {"pan": PAN_A})))
        if isinstance(mh, dict) and "holdings" in mh:
            mh = mh["holdings"]
        assert mh[0]["market_value"] == "15076.01"
        assert mh[0]["unrealized_gain"] == "5076.01"
        mo = _payload(asyncio.run(mcp.call_tool("get_overview", {"pan": PAN_A})))
        assert mo["net_worth"] == "15076.01"
        assert mo["unrealized_gain"] == "5076.01"
    finally:
        world.conn.close()
