"""Issue #146: the total gain percentage counts what was paid into EPF and PPF accounts.

All PANs, names and amounts are made up.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.pans import pan_ids
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "QQQQQ1111Q"


@pytest.fixture
def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Config, sqlite3.Connection, TestClient]]:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 10, 6, 0, tzinfo=UTC))
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Me', 1, '2026-01-01')",
            (PAN,),
        )
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), create_session(conn, scope="full").session_id)
    with client:
        yield cfg, conn, client
    conn.close()


def _add(
    conn: sqlite3.Connection, kind: str, rows: list[tuple[str, str, str]], price: str | None = None
) -> None:
    """One instrument in its own account, with (event type, date, amount) rows."""
    with write_tx(conn):
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES (?, 'Made up', ?, ?, '2026-01-01')",
            ("mf_folio" if kind == "mutual_fund" else kind, kind, PAN),
        ).lastrowid
        inst = conn.execute(
            "INSERT INTO instruments (kind, name, metadata) VALUES (?, ?, '{}')", (kind, kind)
        ).lastrowid
        for event_type, on, amount in rows:
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
                "VALUES (?, ?, ?, ?, '1', ?, ?, '0', 'manual', ?, '{}', '2026-01-01')",
                (event_type, acc, inst, on, amount, amount, f"{kind}:{event_type}:{on}"),
            )
        if price is not None:
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price) "
                "VALUES (?, '2026-12-09', 'manual', ?)",
                (inst, price),
            )


def _shown(cfg: Config, client: TestClient, pid: str | None, bucket: str) -> tuple[str, str, str]:
    """The percentage on Overview, in MCP, and as the Holdings page adds it up."""
    scope = {"bucket": bucket} | ({"pan_id": pid} if pid else {})
    overview = client.get("/api/overview", params=scope | {"period": "1Y"}).json()
    args = {"bucket": bucket} | ({"pan": PAN} if pid else {})
    answer = asyncio.run(create_mcp_server(cfg).call_tool("get_overview", args))
    mcp = answer.structured_content
    assert mcp is not None
    rows = client.get("/api/holdings", params=scope).json()
    cost = sum(Decimal(h["cost_basis"]) for h in rows)
    gain = sum(Decimal(h["unrealized_gain"]) for h in rows)
    return (
        overview["total_gain_pct"],
        mcp.get("result", mcp)["unrealized_gain_pct"],
        f"{gain / cost * 100:.1f}",
    )


@pytest.mark.parametrize(
    ("kinds", "everything"),
    [
        (("ppf",), "15.0"),  # 20 + 10 on 100 + 100
        (("epf",), "15.0"),
        (("epf", "ppf"), "13.3"),  # 20 + 10 + 10 on 300
    ],
)
def test_gain_percentage_counts_epf_and_ppf_contributions(
    env: tuple[Config, sqlite3.Connection, TestClient], kinds: tuple[str, ...], everything: str
) -> None:
    cfg, conn, client = env
    _add(conn, "mutual_fund", [("BUY", "2026-01-10", "100")], price="120")
    for kind in kinds:
        _add(conn, kind, [("CONTRIBUTION", "2026-01-10", "100"), ("INTEREST", "2026-03-31", "10")])
    for pid in (pan_ids(conn)[PAN], None):  # the person, and the family
        assert _shown(cfg, client, pid, "all") == (everything,) * 3
        assert _shown(cfg, client, pid, "fixed_gold") == ("10.0",) * 3
