"""Unchanged seed-demo and parser-fixture outputs stay byte-identical to main.

Checks the self-check contract for the #100/#70 batch: only the intended fields changed;
everything else in the API and MCP responses for seed-demo and an unaffected parser fixture
matches the canonical JSON digest captured from main (d494542) with the clock pinned.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.seed_demo import seed_demo_data
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

ROOT = Path(__file__).resolve().parents[1]

# Canonical JSON SHA-256 of the combined seed-demo API + MCP outputs and the universal CSV
# preview from main @ d494542, with timestamps/random pan_ids/preview tokens normalised and
# the clock pinned to 2026-12-18 06:00 UTC.
UNCHANGED_OUTPUT_SHA256 = "b3b7ea0e52d031d8f88924c5ec982e1364f30ab91bc64a31019cb1951f940a61"
FIXTURE_PREVIEW_SHA256 = "31d1038cd501905299c25e680a58691f07d540a5093f612a74dab5d80cacf01f"


def _normalise(value: object) -> object:
    if isinstance(value, dict):
        out: dict[str, object] = {}
        for key, val in value.items():
            if key.endswith("_at") or key in ("until_date",):
                out[key] = "<ts>" if val is not None else None
            elif key == "pan_id" and isinstance(val, str):
                out[key] = "<pan_id>"
            elif key == "preview_token":
                out[key] = "<token>"
            else:
                out[key] = _normalise(val)
        return out
    if isinstance(value, list):
        return [_normalise(item) for item in value]
    if isinstance(value, str):
        return re.sub(r"\bp[0-9]{12}\b", "<pan_id>", value)
    return value


def _digest(value: object) -> str:
    raw = json.dumps(_normalise(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def test_seed_demo_api_mcp_and_parser_fixture_outputs_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)  # 11:30 IST
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)

    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    sess = create_session(conn, scope="full")
    conn.close()

    out: dict[str, object] = {}
    with TestClient(create_app(cfg), base_url="https://localhost") as client:
        client.cookies.set(session_cookie_name(cfg), sess.session_id)
        meta = client.get("/api/meta").json()
        out["meta"] = meta
        fy = meta["current_fy"]
        for path in (
            "/api/overview",
            "/api/holdings",
            "/api/lots",
            "/api/events?limit=5000",
            "/api/unmatched-sales",
            "/api/reconcile",
            "/api/analytics/look-through",
            f"/api/gains?fy={fy}",
            f"/api/gains/harvest?fy={fy}",
            f"/api/income?fy={fy}",
            "/api/imports",
        ):
            resp = client.get(path)
            out[path] = {"status": resp.status_code, "body": resp.json()}
        for holding in out["/api/holdings"]["body"][:5]:  # type: ignore[index]
            path = f"/api/holdings/{holding['instrument_id']}"
            resp = client.get(path)
            out[path] = {"status": resp.status_code, "body": resp.json()}

    mcp = create_mcp_server(cfg)

    def call(tool: str, args: dict[str, object]) -> object:
        res = asyncio.run(mcp.call_tool(tool, args))
        sc = getattr(res, "structured_content", None)
        return sc.get("result", sc) if isinstance(sc, dict) else sc

    for tool, args in (
        ("list_pans", {}),
        ("get_overview", {}),
        ("get_holdings", {}),
        ("get_unmatched_sales", {}),
        ("get_lots", {}),
        ("list_events", {"limit": 500}),
        ("get_reconcile_status", {}),
        ("get_realized_gains", {"fy": fy}),
        ("get_tax_harvesting", {"fy": fy}),
        ("get_look_through", {}),
        ("get_income_summary", {"fy": fy}),
    ):
        out[f"mcp:{tool}"] = call(tool, args)

    cfg2 = Config.load(data_dir=tmp_path / "fixture-data", config_dir=tmp_path / "fixture-cfg")
    cfg2.ensure_dirs()
    migrate(cfg2.db_path)
    conn2 = connect_rw(cfg2.db_path)
    sess2 = create_session(conn2, scope="full")
    conn2.close()
    raw = (ROOT / "tests" / "fixtures" / "chavanni_universal.csv").read_bytes()
    with TestClient(create_app(cfg2), base_url="https://localhost") as client:
        client.cookies.set(session_cookie_name(cfg2), sess2.session_id)
        resp = client.post(
            "/api/imports/preview",
            files={"file": ("chavanni_universal.csv", raw, "text/csv")},
            headers={"Origin": "https://localhost"},
        )
        fixture_preview = {"status": resp.status_code, "body": resp.json()}
    assert _digest(fixture_preview) == FIXTURE_PREVIEW_SHA256
    out["fixture:chavanni_universal"] = fixture_preview
    assert _digest(out) == UNCHANGED_OUTPUT_SHA256
