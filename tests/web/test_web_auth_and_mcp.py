"""Tests for Web API security/auth, recovery scope, endpoints, and read-only stdio MCP server."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.seed_demo import seed_demo_data
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import (
    _generate_recovery_key,
    create_session,
    issue_bootstrap_token,
    session_cookie_name,
)


def test_web_auth_boundaries_and_portfolio_endpoints(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        rec_key = _generate_recovery_key(conn)
        conn.execute("COMMIT")
    tok = issue_bootstrap_token(conn)
    assert len(tok) > 10
    sess = create_session(conn, scope="full")
    conn.close()

    app = create_app(cfg)
    client = TestClient(app, base_url="https://localhost")

    # /api/health returns strictly {"status": "ok"}
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json() == {"status": "ok"}

    # Protected routes reject unauthenticated access
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/holdings").status_code == 401
    assert client.get("/api/gains?fy=2026-27&pan_id=p123456789012").status_code == 401

    # Recovery key creates passkey_recovery_only session that cannot read portfolio data
    r_rec = client.post("/api/auth/recovery/login", json={"recovery_key": rec_key})
    assert r_rec.status_code == 200
    assert r_rec.json()["scope"] == "passkey_recovery_only"
    assert client.get("/api/overview").status_code == 403

    # Origin header CSRF check blocks foreign origins
    r_bad_origin = client.post(
        "/api/auth/logout",
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_bad_origin.status_code == 403

    # Full session cookie unlocks all endpoints
    client.cookies.clear()
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    ov = client.get("/api/overview")
    assert ov.status_code == 200
    ov_json = ov.json()
    assert float(ov_json["net_worth"]) > 0
    assert "TWR · portfolio" in ov_json["lead_sentence"]

    hs = client.get("/api/holdings").json()
    assert len(hs) >= 14
    first_id = hs[0]["instrument_id"]
    det = client.get(f"/api/holdings/{first_id}")
    assert det.status_code == 200
    assert len(det.json()["lots"]) >= 1

    pid = next(p["pan_id"] for p in client.get("/api/meta").json()["pans"] if p["pan"] == "ABCDE1234F")
    csv_resp = client.get(f"/api/gains/schedule-112a.csv?fy=2026-27&pan_id={pid}")
    assert csv_resp.status_code == 200
    assert "ISIN Code" in csv_resp.text

    # Preview -> Commit -> Reverse over HTTP
    z_csv = (
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"ZZTEST,INE0ZZ901010,2026-10-05,NSE,buy,5,4100.00,Z99\n"
    )
    prev_r = client.post(
        "/api/imports/preview",
        files={"file": ("z.csv", z_csv, "text/csv")},
        headers={"Origin": "https://localhost"},
    )
    assert prev_r.status_code == 200
    prev_data = prev_r.json()
    assert prev_data["new_count"] == 1
    acc_key = prev_data["unconfirmed_accounts"][0]["account_key"]

    comm_r = client.post(
        "/api/imports/commit",
        json={
            "preview_token": prev_data["preview_token"],
            "pan_confirmations": {acc_key: "ABCDE1234F"},
        },
        headers={"Origin": "https://localhost"},
    )
    assert comm_r.status_code == 200
    imp_id = comm_r.json()["import_file_id"]
    assert comm_r.json()["inserted_events"] == 1

    rev_r = client.post(
        f"/api/imports/{imp_id}/reverse",
        headers={"Origin": "https://localhost"},
    )
    assert rev_r.status_code == 200
    assert rev_r.json()["reversed_events"] == 1

    # Manual event, search, note dismiss, and ledger CSV export
    man_r = client.post(
        "/api/manual-events",
        json={
            "pan": "ABCDE1234F",
            "kind": "ppf",
            "name": "Public Provident Fund",
            "event_type": "CONTRIBUTION",
            "trade_date": "2026-04-05",
            "quantity": "1",
            "price": "1",
            "amount": "50000",
        },
        headers={"Origin": "https://localhost"},
    )
    assert man_r.status_code == 200
    srch = client.get("/api/instruments/search?q=HDFC")
    assert srch.status_code == 200 and len(srch.json()) >= 1
    dis = client.post(
        "/api/notes/plan:regular_drag/dismiss",
        json={"action": "snooze", "snooze_days": 7},
        headers={"Origin": "https://localhost"},
    )
    assert dis.status_code == 200
    exp = client.get("/api/export/ledger.csv")
    assert exp.status_code == 200 and "trade_date" in exp.text


def _tool_payload(res: object) -> object:
    sc = getattr(res, "structured_content", None)
    if isinstance(sc, dict) and "result" in sc:
        return sc["result"]
    return sc


def test_mcp_readonly_tools(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    conn.close()

    mcp = create_mcp_server(cfg)
    tools = asyncio.run(mcp.list_tools())
    tools_by_name = {t.name: t for t in tools}
    assert {
        "list_pans",
        "get_overview",
        "get_holdings",
        "get_lots",
        "list_events",
        "get_reconcile_status",
        "get_job_status",
        "get_realized_gains",
        "get_tax_harvesting",
        "get_look_through",
        "get_income_summary",
        "get_foreign_tax_worksheets",
    }.issubset(tools_by_name.keys())

    for tname in ("get_overview", "get_holdings", "get_lots", "get_reconcile_status"):
        bucket_prop = tools_by_name[tname].input_schema["properties"]["bucket"]
        assert bucket_prop["enum"] == [
            "all",
            "mutual_funds",
            "stocks",
            "etfs",
            "equity",
            "nps",
            "fixed_gold",
        ]

    with pytest.raises(ToolError):
        asyncio.run(mcp.call_tool("get_overview", {"bucket": "mf"}))

    res = asyncio.run(mcp.call_tool("get_overview", {}))
    ov = _tool_payload(res)
    assert isinstance(ov, dict) and ov["scope"] == "Family" and ov["priced_holdings_count"] > 0


def test_plan_audit_sends_unknown_amounts_as_null_over_rest_and_mcp(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with conn:
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('ABCDE1234F', 'Me', 1, '2026-01-01')"
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES ('mf_folio', 'Sample AMC', 'F1', 'ABCDE1234F', '2026-01-01')"
        ).lastrowid
        fund = conn.execute(
            "INSERT INTO instruments (kind, isin, name, plan_type) VALUES "
            "('mutual_fund', 'INF000A02011', 'Unpriced Fund - Regular Plan - Growth', 'regular')"
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
            "price, amount, fees, source_kind, dedup_key, created_at) "
            "VALUES ('BUY', ?, ?, '2026-04-10', '10', '80', '800', '0', 'manual', 'u1', '2026-04-10')",
            (acc, fund),
        )
    sess = create_session(conn, scope="full")
    conn.close()

    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    rest = client.get("/api/analytics/look-through")
    assert rest.status_code == 200
    mcp = _tool_payload(asyncio.run(create_mcp_server(cfg).call_tool("get_look_through", {})))
    for payload in (rest.json(), mcp):
        assert [(p["plan_type"], p["market_value"]) for p in payload["plan_audit"]] == [("regular", None)]
        assert payload["regular_plan_value"] is None
        assert payload["estimated_annual_commission_drag"] is None
        assert payload["all_direct"] is False
        assert payload["plan_audit_notes"][1] == "The Regular total leaves out 1 fund with no price."


def test_plan_audit_sends_published_ratios_over_rest_and_mcp(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with conn:
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('ABCDE1234F', 'Me', 1, '2026-01-01')"
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES ('mf_folio', 'Sample AMC', 'F1', 'ABCDE1234F', '2026-01-01')"
        ).lastrowid
        fund = conn.execute(
            "INSERT INTO instruments (kind, isin, name) VALUES "
            "('mutual_fund', 'INF000A02011', 'Sample Fund - Regular Plan - Growth')"
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
            "price, amount, fees, source_kind, dedup_key, created_at) "
            "VALUES ('BUY', ?, ?, '2026-04-10', '10', '80', '800', '0', 'manual', 'u1', '2026-04-10')",
            (acc, fund),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, ?, 'amfi_nav', '10000', 'INR')",
            (fund, today_ist().isoformat()),
        )
        conn.execute(
            "INSERT INTO fund_expense_ratios (scheme_code, isin, ter_regular, ter_direct, ter_date, "
            "fetched_at) VALUES ('1', 'INF000A02011', '1.20', '0.60', ?, '2026-01-01')",
            (today_ist().isoformat(),),
        )
    sess = create_session(conn, scope="full")
    conn.close()

    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    rest = client.get("/api/analytics/look-through")
    assert rest.status_code == 200
    mcp = _tool_payload(asyncio.run(create_mcp_server(cfg).call_tool("get_look_through", {})))
    for payload in (rest.json(), mcp):
        row = payload["plan_audit"][0]
        assert (
            row["regular_ter"],
            row["direct_ter"],
            row["ter"],
            row["ter_date"],
            row["estimated_annual_drag"],
            row["cost_note"],
        ) == ("1.20", "0.60", "1.20", today_ist().isoformat(), "600.00", None)
        assert payload["estimated_annual_commission_drag"] == "600.00"
        assert payload["expense_ratio_source"]["newest_date"] == today_ist().isoformat()


def test_mcp_enhancements_pan_resolution_family_tax_and_filters(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    conn.close()

    mcp = create_mcp_server(cfg)

    # 1. list_pans discovers masked PANs + accounts with zero raw PAN leaks
    pans_res = _tool_payload(asyncio.run(mcp.call_tool("list_pans", {})))
    assert isinstance(pans_res, list) and len(pans_res) == 2
    assert {p["masked_pan"] for p in pans_res} == {"******234F", "******678K"}
    assert all(p["accounts_count"] >= 1 and len(p["accounts"]) == p["accounts_count"] for p in pans_res)
    assert not re.search(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", json.dumps(pans_res))

    # 2. Masked PAN and label resolve identically to raw PAN
    ov_raw = _tool_payload(asyncio.run(mcp.call_tool("get_overview", {"pan": "ABCDE1234F"})))
    ov_masked = _tool_payload(asyncio.run(mcp.call_tool("get_overview", {"pan": "******234F"})))
    ov_label = _tool_payload(asyncio.run(mcp.call_tool("get_overview", {"pan": "Aarav (Primary)"})))
    assert ov_raw == ov_masked == ov_label

    g_raw = _tool_payload(asyncio.run(mcp.call_tool("get_realized_gains", {"pan": "ABCDE1234F"})))
    g_masked = _tool_payload(asyncio.run(mcp.call_tool("get_realized_gains", {"pan": "******234F"})))
    assert g_raw == g_masked and g_masked["pan"] == "******234F"

    h_raw = _tool_payload(asyncio.run(mcp.call_tool("get_tax_harvesting", {"pan": "ABCDE1234F"})))
    h_label = _tool_payload(asyncio.run(mcp.call_tool("get_tax_harvesting", {"pan": "Aarav (Primary)"})))
    assert h_raw == h_label

    inc_raw = _tool_payload(asyncio.run(mcp.call_tool("get_income_summary", {"pan": "ABCDE1234F"})))
    inc_masked = _tool_payload(asyncio.run(mcp.call_tool("get_income_summary", {"pan": "******234F"})))
    assert inc_raw == inc_masked

    # 3. Family-wide realized gains & tax harvesting (pan=None)
    fam_gains = _tool_payload(asyncio.run(mcp.call_tool("get_realized_gains", {"include_rows": True, "limit": 50})))
    assert fam_gains["scope"] == "Family"
    assert fam_gains["pan"] is None
    assert len(fam_gains["by_pan"]) == 2
    assert fam_gains["ltcg_112a_exemption_limit"] == "250000.00"
    assert isinstance(fam_gains["rows"], list) and len(fam_gains["rows"]) == fam_gains["rows_count"]
    assert all(r["owner_pan"] in ("******234F", "******678K") for r in fam_gains["rows"])

    fam_harv = _tool_payload(asyncio.run(mcp.call_tool("get_tax_harvesting", {"limit": 10})))
    assert fam_harv["scope"] == "Family"
    assert len(fam_harv["by_pan"]) == 2
    assert len(fam_harv["gain_suggestions"]) >= 1
    assert all(c["owner_pan"] in ("******234F", "******678K") for c in fam_harv["gain_suggestions"])

    # 4. Full look-through allocations, plan audit, and min_overlap_pct filtering
    lt = _tool_payload(asyncio.run(mcp.call_tool("get_look_through", {"top_n": 10, "min_overlap_pct": 0.0})))
    assert lt["scope"] == "Family"
    assert len(lt["funds"]) >= 5
    assert len([f for f in lt["funds"] if f["status"] == "covered"]) >= 5
    assert len(lt["asset_allocation"]) >= 1
    assert len(lt["sector_allocation"]) >= 1
    assert len(lt["market_cap_allocation"]) >= 1
    assert len(lt["plan_audit"]) >= 5
    assert {p["plan_type"] for p in lt["plan_audit"]} == {"regular", "direct"}
    assert all(p["estimated_annual_drag"] is None for p in lt["plan_audit"])
    assert lt["estimated_annual_commission_drag"] is None and lt["all_direct"] is False
    assert lt["plan_audit_notes"] == ["Expense ratios are missing, so the yearly extra cost isn't known."]
    assert len(lt["high_overlap_pairs"]) >= 1
    assert "sector" in lt["underlying_stocks"][0] and "via_names" in lt["underlying_stocks"][0]
    assert lt["total_value"] is not None and lt["covered_value"] is not None
    assert lt["base_description"] and lt["coverage_description"]

    # 5. Enriched holdings & lots (with tax_term, days_to_ltcg, market_value)
    holdings = _tool_payload(asyncio.run(mcp.call_tool("get_holdings", {"bucket": "stocks"})))["rows"]
    assert len(holdings) >= 1
    assert all("sector" in h and "unrealized_gain" in h and "owner_pans" in h for h in holdings)
    assert all(all(p.startswith("******") for p in h["owner_pans"]) for h in holdings)

    lots = _tool_payload(asyncio.run(mcp.call_tool("get_lots", {"bucket": "mutual_funds"})))["rows"]
    assert len(lots) >= 1
    first_lot = lots[0]
    assert {"owner_pan", "account_label", "tax_term", "tax_section", "days_to_ltcg", "market_value", "unrealized_gain"}.issubset(
        first_lot.keys()
    )
    assert first_lot["owner_pan"] in ("******234F", "******678K")

    # 6. list_events filtering, offset pagination, and date validation
    divs = _tool_payload(asyncio.run(mcp.call_tool("list_events", {"event_type": "DIVIDEND", "limit": 10})))["rows"]
    assert len(divs) >= 5 and all(e["event_type"] == "DIVIDEND" for e in divs)
    assert all("fees" in e and e["owner_pan"] in ("******234F", "******678K") for e in divs)

    divs_page2 = _tool_payload(
        asyncio.run(mcp.call_tool("list_events", {"event_type": "DIVIDEND", "limit": 2, "offset": 2}))
    )["rows"]
    assert [e["id"] for e in divs_page2] == [e["id"] for e in divs[2:4]]

    target_inst = divs[0]["instrument_id"]
    target_date = divs[0]["trade_date"]
    filtered = _tool_payload(
        asyncio.run(
            mcp.call_tool(
                "list_events",
                {
                    "event_type": "DIVIDEND",
                    "instrument_id": target_inst,
                    "from_date": target_date,
                    "to_date": target_date,
                },
            )
        )
    )["rows"]
    assert len(filtered) >= 1 and all(e["instrument_id"] == target_inst for e in filtered)

    with pytest.raises(ToolError, match="Invalid ISO date"):
        asyncio.run(mcp.call_tool("list_events", {"from_date": "not-a-date"}))
