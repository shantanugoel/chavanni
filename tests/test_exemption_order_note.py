"""FY 2024-25 exemption-order rule is attached to the totals, not to the rows (issue #28).

The order in which the single ₹1,25,000 exemption is set against the 10% and 12.5% s.112A
gains matters only when the year has net s.112A gains at both rates and the exemption does not
cover all of them.  Rows stay verified for their own figures; the note and its "Not verified"
label belong beside the exemption and estimated tax.  All data is made up.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.rules import EXEMPTION_ORDER_RULE_ID
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from test_tax_cases import FIXTURES, load_case, load_case_file

FY = "2024-25"
PAN = "ABCDE1234F"


def _both_rates_under_exemption() -> dict:
    """Both FY 2024-25 rates have gains, but ₹1,25,000 covers everything (no tax to split)."""
    return {
        "id": "both-rates-covered",
        "financial_year": FY,
        "inputs": {
            "people": [{"pan": PAN, "name": "Asha Example"}],
            "accounts": [
                {
                    "id": "demat",
                    "pan": PAN,
                    "kind": "demat",
                    "institution": "CDSL",
                    "number": "1201",
                }
            ],
            "instruments": [
                {
                    "id": "PRE",
                    "kind": "equity",
                    "name": "Before July Ltd",
                    "isin": "INE000A01040",
                    "facts": {"listed": True},
                },
                {
                    "id": "POST",
                    "kind": "equity",
                    "name": "From July Ltd",
                    "isin": "INE000A01041",
                    "facts": {"listed": True},
                },
            ],
            "transactions": [
                {
                    "id": "b1", "date": "2022-01-10", "account": "demat", "instrument": "PRE",
                    "type": "BUY", "units": "100", "amount": "50000.00",
                    "charges": "0.00", "stt": "50.00", "facts": {},
                },
                {
                    "id": "s1", "date": "2024-07-22", "account": "demat", "instrument": "PRE",
                    "type": "SELL", "units": "100", "amount": "70000.00",
                    "charges": "0.00", "stt": "70.00", "facts": {},
                },
                {
                    "id": "b2", "date": "2022-02-10", "account": "demat", "instrument": "POST",
                    "type": "BUY", "units": "100", "amount": "50000.00",
                    "charges": "0.00", "stt": "50.00", "facts": {},
                },
                {
                    "id": "s2", "date": "2024-07-23", "account": "demat", "instrument": "POST",
                    "type": "SELL", "units": "100", "amount": "80000.00",
                    "charges": "0.00", "stt": "80.00", "facts": {},
                },
            ],
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }


def _report(case: dict, tmp_path: Path) -> tuple[object, object]:
    loaded = load_case(case, tmp_path)
    try:
        rep = realized_gains(loaded.ledger, FY, PAN, replay=loaded.replay)
    finally:
        loaded.conn.close()
    return rep, loaded


def test_shown_when_both_rates_have_taxable_gains_and_exemption_runs_out(tmp_path: Path) -> None:
    case = load_case_file(FIXTURES / "annual-exemption-both-rates-fy-2024-25.json")
    loaded = load_case(case, tmp_path)
    try:
        rep = realized_gains(loaded.ledger, FY, PAN, replay=loaded.replay)
        assert len(rep.rows) == 2
        for row in rep.rows:
            assert EXEMPTION_ORDER_RULE_ID not in row.rule_ids, row
            assert row.rule_evidence == "verified", row
        # Attached to the exemption and estimated tax, with its Not verified label.
        assert rep.exemption_order_rule_ids == (EXEMPTION_ORDER_RULE_ID,)
        assert rep.exemption_order_rule_evidence == "unverified"
        assert rep.exemption_order_note
        assert "not verified" in rep.exemption_order_note.lower()
        assert "10%" in rep.exemption_order_note and "12.5%" in rep.exemption_order_note
        assert "section-112a-exemption" in rep.exemption_order_note
        assert rep.ltcg_112a_exemption_used > 0 and rep.ltcg_112a_taxable > 0

        cfg, conn = loaded.cfg, loaded.conn
        sess = create_session(conn, scope="full")
        conn.close()
        with TestClient(create_app(cfg), base_url="https://localhost") as client:
            client.cookies.set(session_cookie_name(cfg), sess.session_id)
            pid = next(p["pan_id"] for p in client.get("/api/meta").json()["pans"])
            gains = client.get(f"/api/gains?fy={FY}&pan_id={pid}").json()
            assert gains["exemption_order_rule_ids"] == [EXEMPTION_ORDER_RULE_ID]
            assert gains["exemption_order_rule_evidence"] == "unverified"
            assert gains["exemption_order_note"] == rep.exemption_order_note
            assert [r["rule_evidence"] for r in gains["rows"]] == ["verified", "verified"]
            rules = gains["exemption_order_rules"]
            assert len(rules) == 1
            assert rules[0]["id"] == EXEMPTION_ORDER_RULE_ID
            assert rules[0]["evidence"] == "unverified"
            assert rules[0]["evidence_label"] == "Not verified"
            csv_text = client.get(
                f"/api/gains/schedule-112a.csv?fy={FY}&pan_id={pid}"
            ).text
            assert "Not verified" in csv_text

        mcp = create_mcp_server(cfg)

        def call(name: str, args: dict) -> dict:
            res = asyncio.run(mcp.call_tool(name, args))
            sc = getattr(res, "structured_content", None)
            return sc.get("result", sc) if isinstance(sc, dict) else res

        mg = call("get_realized_gains", {"pan": PAN, "fy": FY, "include_rows": True})
        assert mg["exemption_order_rule_ids"] == [EXEMPTION_ORDER_RULE_ID]
        assert mg["exemption_order_rule_evidence"] == "unverified"
        assert mg["exemption_order_note"] == rep.exemption_order_note
        assert mg["exemption_order_rules"][0]["evidence_label"] == "Not verified"
        assert [r["rule_evidence"] for r in mg["rows"]] == ["verified", "verified"]
        assert EXEMPTION_ORDER_RULE_ID not in mg["rows"][0]["rule_ids"]
        assert EXEMPTION_ORDER_RULE_ID not in mg["rows"][1]["rule_ids"]
    finally:
        pass


def test_not_shown_when_only_one_rate_has_net_112a_gains(tmp_path: Path) -> None:
    case = load_case_file(FIXTURES / "equity-fund-ltcg.json")
    rep, _ = _report(case, tmp_path)
    assert rep.rows and all(r.rule_evidence == "verified" for r in rep.rows)
    assert rep.exemption_order_rule_ids == ()
    assert rep.exemption_order_rule_evidence is None
    assert rep.exemption_order_note is None


def test_not_shown_when_the_exemption_covers_both_rate_sides(tmp_path: Path) -> None:
    rep, _ = _report(_both_rates_under_exemption(), tmp_path)
    assert len(rep.rows) == 2
    assert all(r.rule_evidence == "verified" for r in rep.rows)
    assert rep.ltcg_112a_taxable == 0
    assert rep.exemption_order_rule_ids == ()
    assert rep.exemption_order_rule_evidence is None
    assert rep.exemption_order_note is None


def test_rows_never_cite_the_exemption_order_rule() -> None:
    for path in sorted(FIXTURES.glob("*.json")):
        if json.loads(path.read_text(encoding="utf-8")).get("financial_year") != FY:
            continue
        # Static guard: the rule belongs to the formula, not to any row's own evidence.
        text = path.read_text(encoding="utf-8")
        assert EXEMPTION_ORDER_RULE_ID not in text, path
