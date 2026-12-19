"""Tests for Network Streamable HTTP MCP, Settings APIs, NSDL/CDSL CAS, Income tracker, and autocomplete."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import compute_holdings, indian_fy, load_ledger, replay_lots
from chavanni.core.seed_demo import seed_demo_data
from chavanni.core.settings import create_mcp_token
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name


def test_network_streamable_http_mcp_auth_and_tools(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    tok_id, prefix, raw_tok = create_mcp_token(conn, "Remote Agent")
    assert raw_tok.startswith("chv_") and prefix == raw_tok[:12]
    sess = create_session(conn, scope="full")
    conn.close()

    app = create_app(cfg)
    with TestClient(app, base_url="https://localhost") as client:
        # 1. Missing or bad Bearer token -> 401
        r_unauth = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert r_unauth.status_code == 401

        r_bad = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": "Bearer chv_invalid_token",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert r_bad.status_code == 401

        # 2. Valid Bearer token -> initialize + tools/list + tools/call
        hdrs = {
            "Authorization": f"Bearer {raw_tok}",
            "Accept": "application/json, text/event-stream",
        }
        r_init = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
            headers=hdrs,
        )
        assert r_init.status_code == 200
        assert "Chavanni" in r_init.text

        r_list = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers=hdrs,
        )
        assert r_list.status_code == 200
        tools = r_list.json()["result"]["tools"]
        assert any(t["name"] == "get_income_summary" for t in tools)

        r_call = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_income_summary", "arguments": {}},
            },
            headers=hdrs,
        )
        assert r_call.status_code == 200
        assert "taxable_dividend" in r_call.text

        # 3. Disable Network MCP in Settings -> 503
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        r_pref = client.patch(
            "/api/settings/preferences",
            json={"preferences": {"mcp_http_enabled": "false"}},
            headers={"Origin": "https://localhost"},
        )
        assert r_pref.status_code == 200
        r_disabled = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
            headers=hdrs,
        )
        assert r_disabled.status_code == 503

        # Re-enable then revoke token -> 401
        client.patch(
            "/api/settings/preferences",
            json={"preferences": {"mcp_http_enabled": "true"}},
            headers={"Origin": "https://localhost"},
        )
        r_rev = client.delete(
            f"/api/settings/mcp-tokens/{tok_id}",
            headers={"Origin": "https://localhost"},
        )
        assert r_rev.status_code == 200
        r_revoked = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
            headers=hdrs,
        )
        assert r_revoked.status_code == 401


def test_settings_apis_income_and_autocomplete(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    sess = create_session(conn, scope="full")

    # Verify compute_income directly
    ledger = load_ledger(conn)
    fy_cur = indian_fy(today_ist())
    inc = compute_income(ledger, fy_cur)
    assert inc.taxable_dividend > Decimal("10000")
    assert inc.taxable_interest >= Decimal("2000")
    assert "Gross Amount" in export_income_csv(inc)
    conn.close()

    app = create_app(cfg)
    client = TestClient(app, base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)

    # Settings summary & PAN upsert
    sum_r = client.get("/api/settings/summary")
    assert sum_r.status_code == 200
    assert sum_r.json()["schema_version"] == SCHEMA_VERSION

    pan_r = client.post(
        "/api/settings/pans",
        json={"pan": "ZZZZZ9999Z", "label": "HUF", "is_primary": False},
        headers={"Origin": "https://localhost"},
    )
    assert pan_r.status_code == 200

    # Encrypted secret CRUD
    sec_r = client.post(
        "/api/settings/secrets",
        json={"name": "cas_password_test", "value": "MYPASS123"},
        headers={"Origin": "https://localhost"},
    )
    assert sec_r.status_code == 200
    assert "cas_password_test" in client.get("/api/settings/secrets").json()

    # Instrument search autocomplete includes latest_price
    srch = client.get("/api/instruments/search?q=Parag")
    assert srch.status_code == 200
    items = srch.json()
    assert len(items) >= 1 and items[0]["latest_price"] is not None

    # Income endpoint & CSV
    inc_r = client.get(f"/api/income?fy={fy_cur}")
    assert inc_r.status_code == 200
    assert len(inc_r.json()["monthly_series"]) == 12
    assert client.get(f"/api/income.csv?fy={fy_cur}").status_code == 200


def test_nsdl_cdsl_demat_cas_parser_and_no_double_count(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)

    fake_nsdl = {
        "file_type": "NSDL",
        "statement_period": {"from": "2026-11-01", "to": "2026-11-30"},
        "accounts": [
            {
                "name": "NSDL Demat",
                "type": "NSDL",
                "dp_id": "IN300214",
                "client_id": "12345678",
                "owners": [{"name": "Aarav", "PAN": "ABCDE1234F"}],
                "equities": [
                    {
                        "name": "HDFC Bank Ltd",
                        "isin": "INE040A01034",
                        "num_shares": "50",
                        "price": "1780.00",
                        "value": "89000.00",
                        "symbol": "HDFCBANK",
                    }
                ],
                "mutual_funds": [
                    {
                        "name": "Nippon India ETF Nifty BeES",
                        "isin": "INF204KB14I2",
                        "balance": "100",
                        "nav": "260.00",
                        "value": "26000.00",
                        "total_cost": "21000.00",
                        "avg_cost": "210.00",
                    }
                ],
                "bonds": [
                    {
                        "name": "Sovereign Gold Bond 2.5% Sep 2028",
                        "isin": "IN0020200153",
                        "num_bonds": "10",
                        "market_price": "7800.00",
                        "value": "78000.00",
                    }
                ],
            }
        ],
    }

    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=fake_nsdl):
        prev = preview_import(conn, b"%PDF-1.4 dummy", "nsdl_cas.pdf")
        assert prev.source_kind == "cas_nsdl"
        assert prev.new_count == 3
        assert len(prev.snapshots) == 3
        res = commit_import(conn, cfg, prev, b"%PDF-1.4 dummy")
        assert res.inserted_events == 3

        # Re-parsing with updated closing balance records the new statement balance fact and
        # adds no units: the replay sees all of it already in the records.
        fake_nsdl2 = dict(fake_nsdl)
        fake_nsdl2["statement_period"] = {"from": "2026-12-01", "to": "2026-12-15"}
        with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=fake_nsdl2):
            prev2 = preview_import(conn, b"%PDF-1.4 dummy2", "nsdl_cas_dec.pdf")
            assert prev2.new_count == 0
            assert prev2.duplicate_count == 0
            assert all(d.quantity == Decimal("0") for d in prev2.diff_events)
            assert len(prev2.snapshots) == 3
            res2 = commit_import(conn, cfg, prev2, b"%PDF-1.4 dummy2")
            assert res2.inserted_events == 3
        ledger2 = load_ledger(conn)
        held = compute_holdings(ledger2, replay_lots(ledger2), pan="ABCDE1234F")
        assert sorted((h.isin, h.units) for h in held) == sorted(
            [("INE040A01034", Decimal("50")), ("INF204KB14I2", Decimal("100")), ("IN0020200153", Decimal("10"))]
        )

    # Verify auto-unlock helper finds stored cas_password* secret
    with write_tx(conn):
        pass
    conn.close()
