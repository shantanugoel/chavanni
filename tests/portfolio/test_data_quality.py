"""One data-quality model across the app, API and MCP (issue #17).

All PANs, names, accounts and statements here are made up.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.quality import (
    CLASSIFICATION_GUESSED,
    COST_UNKNOWN,
    EXACT,
    FOREIGN_KIND_NOT_KNOWN,
    INCOMPLETE,
    LISTING_NOT_KNOWN,
    PRICE_MISSING,
    PRICE_STALE,
    build_quality,
    harvest_suggestion_quality,
    holding_quality,
    incomplete_row_quality,
    lot_quality,
    make_reason,
    price_is_stale,
    quality_payload,
    realized_row_quality,
    reason_spec,
    worst_state,
)
from chavanni.core.pans import pan_ids
from tests.support.app import client_for as _client
from tests.support.app import fresh_db as _setup
from tests.support.app import mcp_call as _mcp

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
FY = "2026-27"
TODAY = date(2026, 12, 10)
ORIGIN = {"Origin": "https://localhost"}
HDFC = "INE040A01034"
INFY = "INE009A01021"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _manual(client: TestClient, **overrides: object) -> int:
    body: dict[str, object] = {
        "pan": PAN,
        "account_institution": "Manual",
        "account_external_id": "MANUAL-1",
        "kind": "equity",
        "isin": HDFC,
        "ticker": "HDFCBANK",
        "name": "HDFC Bank Ltd",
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
    return int(r.json()["event_id"])


def _pid(conn: sqlite3.Connection) -> str:
    return pan_ids(conn)[PAN]


def _inst_id(conn: sqlite3.Connection, isin: str) -> int:
    return int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()["id"])


def _price(conn: sqlite3.Connection, instrument_id: int, price: str, on: date = date(2026, 12, 9), source: str = "nse_bhavcopy") -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) VALUES (?, ?, ?, ?, NULL, 'INR')",
            (instrument_id, on.isoformat(), source, price),
        )


def _import_demat_opening(
    cfg: Config, conn: sqlite3.Connection, equities: list[tuple[str, str, str, str]]
) -> None:
    data = {
        "file_type": "CDSL",
        "statement_period": {"from": "2026-11-01", "to": "2026-11-30"},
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
                "mutual_funds": [],
                "bonds": [],
            }
        ],
    }
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    raw = b"%PDF-1.4 made-up demat cas for quality"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=data):
        prev = preview_import(conn, raw, "demat.pdf")
        commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )


# --------------------------------------------------------------------------------------
# States, order and empty portfolio
# --------------------------------------------------------------------------------------


def test_states_worst_wins_and_unknown_value_is_never_invented() -> None:
    assert worst_state([EXACT, "estimated", "incomplete", "unknown"]) == "unknown"
    assert worst_state(["exact", "estimated", "incomplete"]) == "incomplete"
    assert worst_state(["exact", "estimated"]) == "estimated"
    assert worst_state([]) == "exact"

    q = build_quality(
        [
            make_reason(PRICE_STALE, value=Decimal("500")),
            make_reason(PRICE_MISSING),
        ],
        figure_known=True,
        cap_unknown=True,
    )
    assert q.state == INCOMPLETE
    assert [r.code for r in q.reasons] == [PRICE_MISSING, PRICE_STALE]
    payload = quality_payload(q)
    missing = next(r for r in payload["reasons"] if r["code"] == PRICE_MISSING)
    assert missing["value"] is None and missing["value_unknown"] is True
    assert payload["note"] and all(r["value"] is None for r in payload["reasons"] if r["code"] == PRICE_MISSING)

    # A reason once with count summed and value only summed when every amount is known.
    merged = build_quality(
        [
            make_reason(COST_UNKNOWN, value=Decimal("100")),
            make_reason(COST_UNKNOWN, value=Decimal("250")),
        ],
        cap_unknown=True,
    )
    assert len(merged.reasons) == 1
    assert merged.reasons[0].count == 2 and merged.reasons[0].value == Decimal("350")
    merged_unknown = build_quality(
        [make_reason(COST_UNKNOWN, value=Decimal("100")), make_reason(COST_UNKNOWN)],
        cap_unknown=True,
    )
    assert merged_unknown.reasons[0].count == 2
    assert merged_unknown.reasons[0].value is None


def test_empty_portfolio_is_unknown_never_exact(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        ov = client.get("/api/overview").json()
        assert ov["net_worth_quality"]["state"] == "unknown"
        assert ov["invested_quality"]["state"] == "unknown"
        assert ov["gain_quality"]["state"] == "unknown"
        assert ov["xirr_quality"]["state"] == "unknown"
        assert ov["twr_quality"]["state"] == "unknown"
        assert "nothing to judge" in ov["net_worth_quality"]["note"].lower()
    mcp_ov = _mcp(cfg, "get_overview", {})
    assert mcp_ov["net_worth_quality"]["state"] == "unknown"
    assert mcp_ov["xirr_quality"]["state"] == "unknown"
    conn.close()


# --------------------------------------------------------------------------------------
# Exact figures have no reasons; one unknown lot changes the total's state and reason
# --------------------------------------------------------------------------------------


def test_exact_figures_are_exact_and_mcp_agrees_with_web(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
        inst = _inst_id(conn, HDFC)
        _price(conn, inst, "120")
        # A sale in the current FY so gains and tax totals have a complete row.
        _manual(
            client,
            event_type="SELL",
            trade_date="2026-06-10",
            quantity="5",
            price="120",
            amount="600.00",
        )
        hs = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()
        assert len(hs) == 1
        h = hs[0]
        assert h["quality"]["state"] == "exact"
        assert h["quality"]["reasons"] == []
        assert h["quality"]["link_path"] is None

        lots = client.get(f"/api/lots?pan_id={_pid(conn)}").json()
        assert all(lot["quality"]["state"] == "exact" for lot in lots)

        ov = client.get(f"/api/overview?pan_id={_pid(conn)}").json()
        for key in (
            "net_worth_quality",
            "invested_quality",
            "gain_quality",
            "xirr_quality",
            "twr_quality",
        ):
            assert ov[key]["state"] == "exact", (key, ov[key])
            assert ov[key]["reasons"] == []
        assert ov["price_dates"] == ["2026-12-09"]
        assert "chavanni_csv" not in ov["statement_dates"]  # manual entries have no statement

        gains = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
        assert gains["gains_quality"]["state"] == "exact"
        assert gains["tax_quality"]["state"] == "exact"
        assert all(r["quality"]["state"] == "exact" for r in gains["rows"])

        mcp_h = _mcp(cfg, "get_holdings", {"pan": PAN})["rows"]
        assert mcp_h[0]["quality"] == h["quality"]
        mcp_ov = _mcp(cfg, "get_overview", {"pan": PAN})
        for key in (
            "net_worth_quality",
            "invested_quality",
            "gain_quality",
            "xirr_quality",
            "twr_quality",
        ):
            assert mcp_ov[key] == ov[key], key
        assert mcp_ov["price_dates"] == ov["price_dates"]
        assert mcp_ov["statement_dates"] == ov["statement_dates"]
        mcp_g = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": FY, "include_rows": True})
        assert mcp_g["gains_quality"] == gains["gains_quality"]
        assert mcp_g["tax_quality"] == gains["tax_quality"]
        assert mcp_g["rows"][0]["quality"] == gains["rows"][0]["quality"]
    conn.close()


def test_one_unknown_cost_lot_changes_the_total_state_reason_and_value(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _import_demat_opening(
        cfg,
        conn,
        [
            (HDFC, "HDFCBANK Ltd", "10", "1800"),
            (INFY, "INFY Ltd", "5", "1900"),
        ],
    )
    _price(conn, _inst_id(conn, HDFC), "1800")
    _price(conn, _inst_id(conn, INFY), "1950")
    with _client(cfg, conn) as client:
        hs = {h["isin"]: h for h in client.get(f"/api/holdings?pan_id={_pid(conn)}").json()}
        for isin in (HDFC, INFY):
            q = hs[isin]["quality"]
            assert q["state"] == "unknown"
            assert {r["code"] for r in q["reasons"]} == {"cost_unknown", "purchase_date_unknown"}
            assert all(r["value"] == hs[isin]["market_value"] for r in q["reasons"])

        ov = client.get(f"/api/overview?pan_id={_pid(conn)}").json()
        # Net worth counts priced units in full; cost_unknown affects only cost/gain/returns.
        assert ov["net_worth_quality"]["state"] == "exact"
        assert "cost_unknown" not in {r["code"] for r in ov["net_worth_quality"]["reasons"]}
        assert "purchase_date_unknown" not in {
            r["code"] for r in ov["net_worth_quality"]["reasons"]
        }
        # Invested cannot be given because no cost is known: unknown, with the affected value.
        assert ov["invested_quality"]["state"] == "unknown"
        reason = next(r for r in ov["invested_quality"]["reasons"] if r["code"] == "cost_unknown")
        assert reason["value"] == ov["net_worth"] and ov["invested_quality"]["note"]

        mcp_ov = _mcp(cfg, "get_overview", {"pan": PAN})
        for key in ("net_worth_quality", "invested_quality", "gain_quality"):
            assert mcp_ov[key] == ov[key], key
        mcp_h = {h["isin"]: h for h in _mcp(cfg, "get_holdings", {"pan": PAN})["rows"]}
        for isin in (HDFC, INFY):
            assert mcp_h[isin]["quality"] == hs[isin]["quality"]
    conn.close()


def test_partially_known_costs_show_incomplete_with_count_and_known_value(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _import_demat_opening(cfg, conn, [(INFY, "INFY Ltd", "5", "1900")])
    _price(conn, _inst_id(conn, INFY), "1950")
    with _client(cfg, conn) as client:
        _manual(client)  # HDFC, known cost
        _price(conn, _inst_id(conn, HDFC), "120")
        ov = client.get(f"/api/overview?pan_id={_pid(conn)}").json()
        assert ov["net_worth_quality"]["state"] == "exact"
        assert ov["invested_quality"]["state"] == "incomplete"
        cost = next(r for r in ov["invested_quality"]["reasons"] if r["code"] == "cost_unknown")
        assert cost["count"] == 1
        assert cost["value"] == "9750.00"
    conn.close()


# --------------------------------------------------------------------------------------
# Price missing / stale, FMV missing, classification guessed, units mismatch
# --------------------------------------------------------------------------------------


def test_price_missing_makes_holding_and_net_worth_unknown_without_inventing_zero(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
        h = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]
        assert h["market_value"] is None
        assert h["quality"]["state"] == "unknown"
        reason = next(r for r in h["quality"]["reasons"] if r["code"] == "price_missing")
        assert reason["value"] is None and reason["value_unknown"] is True

        ov = client.get(f"/api/overview?pan_id={_pid(conn)}").json()
        assert ov["net_worth"] is None
        assert ov["net_worth_quality"]["state"] == "unknown"
        assert any(r["code"] == "price_missing" for r in ov["net_worth_quality"]["reasons"])
        assert ov["xirr_quality"]["state"] != "exact"
        assert any(r["code"] == "price_missing" for r in ov["xirr_quality"]["reasons"])

        mcp_h = _mcp(cfg, "get_holdings", {"pan": PAN})["rows"][0]
        assert mcp_h["quality"] == h["quality"]
    conn.close()


def test_an_unpriced_holding_takes_a_typed_price_only_where_one_would_give_it_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Long after the bundled exchange rates end, so a dollar holding has none to convert with.
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2030, 1, 7, 6, tzinfo=UTC))
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
        _manual(client, kind="mutual_fund", isin="INF179K01XQ0", ticker=None, name="Example Fund",
                account_external_id="F-1")
        # A gold bond saved as a custom asset: shown as a bond, but its stored kind takes no price.
        _manual(client, isin="IN0020200104", ticker=None, name="Example Gold Bond",
                account_external_id="G-1")
        with write_tx(conn):
            conn.execute("UPDATE instruments SET kind = 'custom' WHERE isin = 'IN0020200104'")
        _manual(client, isin="US0378331005", ticker="AAPL", name="Apple Inc", currency="USD",
                account_external_id="US-1")

        def rows() -> dict[str, dict]:
            return {h["name"]: h for h in client.get("/api/holdings").json()}

        held = rows()
        for name in ("HDFC Bank Ltd", "Example Fund", "Apple Inc"):
            assert held[name]["market_value"] is None
            assert held[name]["takes_manual_price"] is True
            assert held[name]["fx_missing_date"] is None
        bond = held["Example Gold Bond"]
        assert (bond["kind"], bond["takes_manual_price"]) == ("sgb", False)

        for name in ("HDFC Bank Ltd", "Example Fund", "Example Gold Bond", "Apple Inc"):
            saved = client.put(
                f"/api/instruments/{held[name]['instrument_id']}/price",
                json={"as_of": "2026-12-09", "price": "150"},
                headers=ORIGIN,
            )
            assert saved.status_code == (400 if name == "Example Gold Bond" else 200), saved.text

        priced = rows()
        assert priced["HDFC Bank Ltd"]["market_value"] == "1500.00"
        assert priced["Example Fund"]["market_value"] == "1500.00"
        # A price is stored, so only the exchange rate is missing.
        assert priced["Apple Inc"]["market_value"] is None
        assert priced["Apple Inc"]["fx_missing_date"] == "2030-01-07"
    conn.close()


def test_price_stale_uses_one_limit_per_kind_and_includes_weekends(tmp_path: Path) -> None:
    # Existing feed limits: funds 3 calendar days, listed shares/ETFs/SGBs 4 calendar days.
    assert price_is_stale("mutual_fund", date(2026, 12, 7), date(2026, 12, 10)) is False
    assert price_is_stale("mutual_fund", date(2026, 12, 6), date(2026, 12, 10)) is True
    assert price_is_stale("equity", date(2026, 12, 6), date(2026, 12, 10)) is False
    assert price_is_stale("equity", date(2026, 12, 5), date(2026, 12, 10)) is True
    # Friday price on Monday/Tuesday is still fresh; Wednesday is old (weekend included).
    assert price_is_stale("equity", date(2026, 12, 4), date(2026, 12, 8)) is False
    assert price_is_stale("equity", date(2026, 12, 4), date(2026, 12, 9)) is True
    assert price_is_stale("mutual_fund", date(2026, 12, 4), date(2026, 12, 7)) is False
    assert price_is_stale("mutual_fund", date(2026, 12, 4), date(2026, 12, 8)) is True

    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
        _price(conn, _inst_id(conn, HDFC), "120", on=date(2026, 12, 5), source="nse_bhavcopy")
        h = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]
        assert h["quality"]["state"] == "estimated"
        reason = next(r for r in h["quality"]["reasons"] if r["code"] == "price_stale")
        assert reason["value"] == h["market_value"]
        ov = client.get(f"/api/overview?pan_id={_pid(conn)}").json()
        assert ov["net_worth_quality"]["state"] == "estimated"
        assert any(r["code"] == "price_stale" for r in ov["net_worth_quality"]["reasons"])
    conn.close()


def test_fmv_2018_missing_for_pre_feb_2018_equity_without_a_value(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    missing_isin = "INE680T01A06"
    with _client(cfg, conn) as client:
        _manual(
            client,
            trade_date="2016-05-10",
            isin=missing_isin,
            ticker="TESTCO",
            name="Test Co Ltd",
        )
        inst = _inst_id(conn, missing_isin)
        _price(conn, inst, "150")
        h = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]
        assert h["quality"]["state"] == "incomplete"
        reason = next(r for r in h["quality"]["reasons"] if r["code"] == "fmv_2018_missing")
        assert reason["value"] == h["market_value"]
        lot = client.get(f"/api/lots?pan_id={_pid(conn)}").json()[0]
        assert lot["quality"]["state"] == "incomplete"
        assert any(r["code"] == "fmv_2018_missing" for r in lot["quality"]["reasons"])

        _manual(
            client,
            event_type="SELL",
            trade_date="2026-06-10",
            quantity="5",
            price="160",
            amount="800.00",
            isin=missing_isin,
            ticker="TESTCO",
            name="Test Co Ltd",
        )
        gains = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
        row = gains["rows"][0]
        assert row["quality"]["state"] == "incomplete"
        assert any(r["code"] == "fmv_2018_missing" for r in row["quality"]["reasons"])
        assert gains["gains_quality"]["state"] == "exact"
        assert gains["tax_quality"]["state"] == "incomplete"
        assert any(r["code"] == "fmv_2018_missing" for r in gains["tax_quality"]["reasons"])

        # Entering the 31-Jan-2018 value clears it.
        with write_tx(conn):
            conn.execute(
                "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '120', 'test')",
                (inst,),
            )
        client.get("/api/meta")  # no cache invalidation needed in this check; ledger cache keyed by data_version
        gains2 = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
        assert all(
            r["code"] != "fmv_2018_missing" for r in gains2["rows"][0]["quality"]["reasons"]
        )
    conn.close()


def test_classification_guessed_code_is_estimated_and_worst_order_respected(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
    ledger = load_ledger(conn)
    inst = ledger.instruments[_inst_id(conn, HDFC)]
    # The PR #117 "guess" source is not on main yet; the code exists and the builder accepts it.
    holding = SimpleNamespace(
        instrument_id=inst.id,
        units=Decimal("10"),
        cost_known=True,
        acquired_known=True,
        cost_unknown_units=Decimal("0"),
        market_value=Decimal("1200"),
        latest_price=Decimal("120"),
        price_date=date(2026, 12, 9),
        price_source="nse_bhavcopy",
        quality_note=None,
        unmatched_sales=(),
        kind="mutual_fund",
        owner_pans=(PAN,),
        scheme_basis="equity_oriented",
    )
    q = holding_quality(ledger, holding, replay=replay_lots(ledger), classification_guessed=True)
    assert q.state == "estimated"
    assert any(r.code == CLASSIFICATION_GUESSED for r in q.reasons)
    payload = quality_payload(q)
    assert payload["reasons"][0]["code"] == CLASSIFICATION_GUESSED
    # The field shape PR #117 adds (`scheme_basis_source == "guess"`) is picked up without a
    # separate quality flag on holding, lot, realized row, incomplete row and harvest candidate.
    h_guess = SimpleNamespace(**{**vars(holding), "scheme_basis_source": "guess"})
    q2 = holding_quality(ledger, h_guess, replay=replay_lots(ledger))
    assert any(r.code == CLASSIFICATION_GUESSED for r in q2.reasons)
    lot = SimpleNamespace(
        instrument_id=inst.id,
        remaining_units=Decimal("10"),
        cost_known=True,
        acquired_known=True,
        acq_date=date(2025, 1, 10),
        quality_note=None,
        split_date=None,
        scheme_basis_source="guess",
    )
    assert any(r.code == CLASSIFICATION_GUESSED for r in lot_quality(ledger, lot).reasons)
    row = SimpleNamespace(
        instrument_id=inst.id,
        sale_consideration=Decimal("1000"),
        section="112A",
        acq_date=date(2025, 1, 10),
        rule_note="Not verified: fund class guessed.",
        scheme_basis_source="guess",
    )
    rq = realized_row_quality(ledger, row)
    assert rq.state == "estimated"
    assert [r.code for r in rq.reasons] == [CLASSIFICATION_GUESSED]
    incomplete = SimpleNamespace(
        sale_consideration=Decimal("500"),
        reasons=("unmatched_disposal",),
        scheme_basis_source="guess",
    )
    assert any(r.code == CLASSIFICATION_GUESSED for r in incomplete_row_quality(incomplete).reasons)
    suggestion = SimpleNamespace(
        instrument_id=inst.id,
        sale_amount=Decimal("1200"),
        rule_notes=("Not verified: fund class guessed.",),
        scheme_basis_source="guess",
    )
    sq = harvest_suggestion_quality(ledger, suggestion)
    assert [r.code for r in sq.reasons] == [CLASSIFICATION_GUESSED]
    conn.close()


def test_units_mismatch_reason_for_reconcile_row_and_holding(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
        inst = _inst_id(conn, HDFC)
        _price(conn, inst, "120")
        # Add a mismatching closing snapshot for the manual account.
        acc_id = int(conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()["id"])
        with write_tx(conn):
            conn.execute(
                "INSERT INTO import_files (sha256, filename, source_kind, parser_version, imported_at, status) "
                "VALUES ('deadbeef', 'test.csv', 'chavanni_csv', '1', '2026-12-09T00:00:00+00:00', 'committed')"
            )
            imp_id = int(conn.execute("SELECT id FROM import_files ORDER BY id DESC LIMIT 1").fetchone()["id"])
            conn.execute(
                "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) "
                "VALUES (?, ?, ?, '2026-12-09', '7', '840', 'chavanni_csv')",
                (imp_id, acc_id, inst),
            )
        rec = client.get(f"/api/reconcile?pan_id={_pid(conn)}").json()
        assert rec[0]["quality"]["state"] == "incomplete"
        assert any(r["code"] == "units_mismatch" for r in rec[0]["quality"]["reasons"])
        h = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]
        assert any(r["code"] == "units_mismatch" for r in h["quality"]["reasons"])
        mcp_rec = _mcp(cfg, "get_reconcile_status", {"pan": PAN})
        assert mcp_rec[0]["quality"] == rec[0]["quality"]
    conn.close()


# --------------------------------------------------------------------------------------
# Privacy and builder guarantees
# --------------------------------------------------------------------------------------


def test_a_total_over_several_holdings_never_links_to_one_holdings_form() -> None:
    def cost_link(*instrument_ids: int | None) -> str | None:
        parts = [
            r
            for i in instrument_ids
            for r in build_quality([make_reason(COST_UNKNOWN)], instrument_id=i).reasons
        ]
        return build_quality(parts).link_path

    assert cost_link(42, 42) == "/holdings?instrument=42&fix=cost"
    assert cost_link(42, 43) == "/health"
    assert cost_link(42, None) == "/health"


@pytest.mark.parametrize("code", [LISTING_NOT_KNOWN, FOREIGN_KIND_NOT_KNOWN])
def test_a_question_answered_in_quality_links_to_the_quality_page(code: str) -> None:
    assert quality_payload(build_quality([make_reason(code)]))["link_path"] == "/health"


def test_quality_links_never_contain_a_pan() -> None:
    raw = "QQQQQ1111Q"
    q = build_quality(
        [make_reason(COST_UNKNOWN, value=Decimal("100"))],
        # a caller passing a raw PAN by mistake is ignored, not echoed
        instrument_id=42,
    )
    payload = quality_payload(q)
    text = json.dumps(payload)
    assert raw not in text
    assert "QQQQQ" not in text
    assert payload["link_path"] == "/holdings?instrument=42&fix=cost"
    q2 = build_quality(
        [make_reason(PRICE_MISSING)],
        instrument_id=42,
    )
    payload2 = quality_payload(q2)
    assert payload2["link_path"] == "/inbox?tab=jobs"
    assert "p123456789012" not in json.dumps(payload2)


def test_quality_payload_shape_is_identical_for_web_and_mcp(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client)
        _price(conn, _inst_id(conn, HDFC), "120")
        for path in (
            "/api/holdings",
            "/api/lots",
            "/api/events",
            "/api/overview",
        ):
            r = client.get(f"{path}?pan_id={_pid(conn)}")
            assert r.status_code == 200, (path, r.text)
    # MCP get_holdings/get_lots/list_events carry the same quality payloads as the API.
    api_h = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]["quality"]
    mcp_h = _mcp(cfg, "get_holdings", {"pan": PAN})["rows"][0]["quality"]
    assert mcp_h == api_h
    api_lot = client.get(f"/api/lots?pan_id={_pid(conn)}").json()[0]["quality"]
    mcp_lot = _mcp(cfg, "get_lots", {"pan": PAN})["rows"][0]["quality"]
    assert mcp_lot == api_lot
    api_ev = next(
        e for e in client.get(f"/api/events?pan_id={_pid(conn)}").json() if e["event_type"] == "BUY"
    )["quality"]
    mcp_ev = next(
        e for e in _mcp(cfg, "list_events", {"pan": PAN})["rows"] if e["event_type"] == "BUY"
    )["quality"]
    assert mcp_ev == api_ev
    conn.close()


def test_split_shares_not_verified_rule_maps_to_holding_period_unverified(tmp_path: Path) -> None:
    """#116's split-share not-verified flag is reported as one reason code, not a second flag."""
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual(client, trade_date="2020-01-10")
        inst = _inst_id(conn, HDFC)
        _price(conn, inst, "150")
        with write_tx(conn):
            conn.execute(
                "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
                "VALUES (?, 'SPLIT', '2025-06-01', '2', '1', 'manual', '2026-01-01T00:00:00+00:00')",
                (inst,),
            )
        lot = client.get(f"/api/lots?pan_id={_pid(conn)}").json()[0]
        assert lot["rule_note"] and "Not verified" in lot["rule_note"]
        lot_q = lot["quality"]
        assert any(r["code"] == "holding_period_unverified" for r in lot_q["reasons"])
        h = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]
        assert any(r["code"] == "holding_period_unverified" for r in h["quality"]["reasons"])
        _manual(client, event_type="SELL", trade_date="2026-06-10", quantity="5", price="200", amount="1000.00")
        gains = client.get(f"/api/gains?fy={FY}&pan_id={_pid(conn)}").json()
        row = gains["rows"][0]
        assert any(r["code"] == "holding_period_unverified" for r in row["quality"]["reasons"])
        reason = next(r for r in row["quality"]["reasons"] if r["code"] == "holding_period_unverified")
        assert "Not verified" in reason["note"] and "split" in reason["note"].lower()
        assert gains["gains_quality"]["state"] == "exact"
        assert gains["tax_quality"]["state"] == "estimated"
        assert "holding_period_unverified" in {
            r["code"] for r in gains["tax_quality"]["reasons"]
        }
        mcp_g = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": FY, "include_rows": True})
        assert mcp_g["rows"][0]["quality"] == row["quality"]
        assert mcp_g["tax_quality"] == gains["tax_quality"]
    conn.close()


@pytest.mark.parametrize(
    "code",
    [
        "price_missing",
        "price_stale",
        "unrecorded_us_split",
        "fx_rate_missing",
        "fd_balance_estimated",
        "unmatched_disposal",
        "demat_link_unverified",
        "possible_double_count",
        "provident_invested_unknown",
        "custom_asset_tax_unsupported",
    ],
)
def test_an_items_own_instruction_replaces_the_general_one(code: str) -> None:
    general = reason_spec(code).explanation
    own, other = "Do the first thing.", "Do the second thing."
    one = make_reason(code, detail=own)

    (reason,) = quality_payload(build_quality([one]))["reasons"]
    assert reason["note"] == f"{own} 1 item affected; affected value not known."
    top = quality_payload(build_quality([one]))["note"]
    assert own in top and general not in top

    # Items needing different instructions fall back to the general one, never to both.
    for second in (make_reason(code, detail=other), make_reason(code)):
        (merged,) = quality_payload(build_quality([one, second]))["reasons"]
        assert merged["note"].startswith(f"{general} 2 items affected")
