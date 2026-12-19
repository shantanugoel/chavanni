"""Unknown purchase-date units and FIFO order (issue #129).

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from chavanni.core import clock
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.models import (
    Account,
    CorporateAction,
    Instrument,
    Ledger,
    LedgerEvent,
    PanInfo,
    PricePoint,
    SchemeClassRow,
    StatementSnapshot,
)
from chavanni.core.ledger.quality import PURCHASE_DATE_UNKNOWN
from chavanni.core.tax.gains import realized_gains, tax_harvesting

PAN = "QQQQQ1111Q"
PAN2 = "WWWWW1234W"
FY = "2025-26"
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 6, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _d(s: str) -> date:
    return date.fromisoformat(s)


class Book:
    def __init__(self, pan: str = PAN, as_of: str = "2026-06-01") -> None:
        self.as_of = _d(as_of)
        self.pans = {pan: PanInfo(pan=pan, label="Test Person", is_primary=True, pan_id="p1")}
        self.accounts: dict[int, Account] = {}
        self.instruments: dict[int, Instrument] = {}
        self.events: list[LedgerEvent] = []
        self.actions: dict[int, list[CorporateAction]] = defaultdict(list)
        self.scheme_classes: dict[int, list[SchemeClassRow]] = defaultdict(list)
        self.nav_2018: dict[int, Decimal] = {}
        self.prices_by_inst: dict[int, list[PricePoint]] = defaultdict(list)
        self.snapshots: list[StatementSnapshot] = []
        self._next_acc = 1
        self._next_inst = 1
        self._next_ev = 1
        self._next_snap = 1
        self.pan = pan

    def account(
        self,
        ext: str,
        pan: str | None = None,
        kind: str = "demat",
        institution: str = "TestBroker",
    ) -> int:
        aid = self._next_acc
        self._next_acc += 1
        self.accounts[aid] = Account(
            id=aid,
            kind=kind,
            institution=institution,
            external_id=ext,
            owner_pan=pan if pan is not None else self.pan,
            holding_pattern="single",
            owner_confirmed_at=None,
            status="active",
            superseded_by=None,
        )
        return aid

    def instrument(self, kind: str = "equity", name: str = "Test Ltd") -> int:
        iid = self._next_inst
        self._next_inst += 1
        self.instruments[iid] = Instrument(
            id=iid,
            kind=kind,
            isin=f"INE000T{self._next_inst:05d}",
            amfi_code=None,
            ticker=None,
            exchange=None,
            name=name,
            amc=None,
            category=None,
            sub_category=None,
            plan_type=None,
            option_type=None,
            sector=None,
            market_cap=None,
            ter=None,
            currency="INR",
            metadata={},
        )
        self.scheme_classes[iid].append(
            SchemeClassRow(
                instrument_id=iid,
                effective_from=_d("1990-01-01"),
                effective_to=None,
                basis="equity_oriented",
                source="user",
            )
        )
        return iid

    def event(
        self,
        etype: str,
        day: str,
        qty: str,
        amount: str,
        *,
        acc: int,
        inst: int,
        fees: str = "0",
        price: str = "0",
        detail: dict | None = None,
        source: str = "manual",
        statement_units: str | None = None,
    ) -> int:
        eid = self._next_ev
        self._next_ev += 1
        self.events.append(
            LedgerEvent(
                id=eid,
                event_type=etype,
                account_id=acc,
                instrument_id=inst,
                trade_date=_d(day),
                settle_date=None,
                quantity=D(qty),
                price=D(price),
                amount=D(amount),
                fees=D(fees),
                currency="INR",
                related_event_id=None,
                source_kind=source,
                import_file_id=None,
                dedup_key=f"k{eid}",
                occurrence_index=0,
                detail=detail or {},
                statement_units=D(statement_units) if statement_units is not None else None,
            )
        )
        return eid

    def snapshot(self, acc: int, inst: int, as_of: str, units: str) -> None:
        sid = self._next_snap
        self._next_snap += 1
        self.snapshots.append(
            StatementSnapshot(
                id=sid,
                import_file_id=1,
                account_id=acc,
                instrument_id=inst,
                as_of=_d(as_of),
                reported_units=D(units),
                reported_value=None,
                source_kind="cas_cdsl",
            )
        )

    def price(self, inst: int, day: str, price: str) -> None:
        self.prices_by_inst[inst].append(
            PricePoint(
                instrument_id=inst,
                as_of=_d(day),
                source="nse_bhavcopy",
                price=D(price),
                prev_close=None,
                currency="INR",
            )
        )

    def ledger(self) -> Ledger:
        return Ledger(
            as_of=self.as_of,
            pans=dict(self.pans),
            accounts=dict(self.accounts),
            instruments=dict(self.instruments),
            events=list(self.events),
            corporate_actions=dict(self.actions),
            prices_by_inst=dict(self.prices_by_inst),
            scheme_classes=dict(self.scheme_classes),
            nav_2018=dict(self.nav_2018),
            snapshots=list(self.snapshots),
            mf_holdings={},
            import_latest_dates={},
        )


OPEN_UNKNOWN = {
    "opening_balance_only": True,
    "demat_opening_balance": True,
    "cost_known": False,
    "acquired_known": False,
}


def test_issue_example_gain_is_unknown_until_date_and_cost_entered():
    b = Book()
    broker = b.account("Z001", kind="broker", institution="Zerodha")
    demat = b.account("1208160099990001", kind="demat", institution="CDSL")
    inst = b.instrument()
    b.event("BUY", "2025-01-10", "30", "300", acc=broker, inst=inst, price="10")
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "100",
        "2000",
        acc=demat,
        inst=inst,
        price="20",
        detail=OPEN_UNKNOWN,
        statement_units="100",
    )
    b.event("SELL", "2025-06-01", "50", "1250", acc=broker, inst=inst, price="25")

    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    assert report.rows == []
    assert report.excluded_sales_count == 1
    assert report.totals_complete is False
    assert sum(r.units for r in report.incomplete_rows) == D("50")
    assert all(r.actual_cost is None and r.acq_date is None and r.term is None for r in report.incomplete_rows)
    assert {r.sell_event_id for r in report.incomplete_rows} == {3}
    # Hand figures: proceeds 50 * 25 = 1250; with the cost of the old 100 units at 2000
    # and original date 2025-02-01, 30 units come from the Jan buy (300) and 20 from the old
    # lot (20/100 * 2000 = 400): gain (750-300) + (500-400) = 450 + 100 = 550 STCG.
    b2 = Book()
    broker2 = b2.account("Z001", kind="broker", institution="Zerodha")
    demat2 = b2.account("1208160099990001", kind="demat", institution="CDSL")
    inst2 = b2.instrument()
    b2.event("BUY", "2025-01-10", "30", "300", acc=broker2, inst=inst2, price="10")
    b2.event(
        "OPENING_LOT",
        "2025-03-31",
        "100",
        "1400",
        acc=demat2,
        inst=inst2,
        price="20",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2025-02-01",
            "cost_entered_by_user": True,
            "entered_for_units": "70",
        },
        statement_units="100",
    )
    b2.event("SELL", "2025-06-01", "50", "1250", acc=broker2, inst=inst2, price="25")
    rep2 = replay_lots(b2.ledger())
    report2 = realized_gains(b2.ledger(), FY, PAN, replay=rep2)
    assert report2.incomplete_rows == []
    assert [(r.units, r.gain, r.term) for r in report2.rows] == [
        (D("30"), D("450"), "STCG"),
        (D("20"), D("100"), "STCG"),
    ]
    assert report2.stcg_111a_gain == D("550")


def test_unknown_units_fewer_than_sale_leave_earliest_known_units_known():
    b = Book()
    acc = b.account("A1", kind="demat")
    other = b.account("A2", kind="demat")
    inst = b.instrument()
    b.event("BUY", "2024-01-10", "30", "300", acc=acc, inst=inst, price="10")
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "10",
        "80",
        acc=other,
        inst=inst,
        price="8",
        detail=OPEN_UNKNOWN,
        statement_units="10",
    )
    b.event("SELL", "2025-06-01", "25", "625", acc=acc, inst=inst, price="25")
    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    # 10 unknown units can be older; 25 - 10 = 15 of the known lot are certainly sold.
    assert [(r.units, r.gain, r.term) for r in report.rows] == [(D("15"), D("225"), "LTCG")]
    assert sum(r.units for r in report.incomplete_rows) == D("10")
    assert report.ltcg_112a_gain == D("225")


def test_unknown_units_as_many_as_sale_make_all_uncertain():
    b = Book()
    acc = b.account("A1", kind="demat")
    other = b.account("A2", kind="demat")
    inst = b.instrument()
    b.event("BUY", "2024-01-10", "30", "300", acc=acc, inst=inst, price="10")
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "100",
        "2000",
        acc=other,
        inst=inst,
        price="20",
        detail=OPEN_UNKNOWN,
        statement_units="100",
    )
    b.event("SELL", "2025-06-01", "30", "750", acc=acc, inst=inst, price="25")
    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    assert report.rows == []
    assert sum(r.units for r in report.incomplete_rows) == D("30")


def test_unknown_in_another_pan_does_not_change_the_sale():
    b = Book()
    acc = b.account("A1", kind="demat")
    other_pan_acc = b.account("B1", kind="demat", pan=PAN2)
    inst = b.instrument()
    b.event("BUY", "2025-01-10", "30", "300", acc=acc, inst=inst, price="10")
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "100",
        "2000",
        acc=other_pan_acc,
        inst=inst,
        price="20",
        detail=OPEN_UNKNOWN,
        statement_units="100",
    )
    b.event("SELL", "2025-06-01", "30", "750", acc=acc, inst=inst, price="25")
    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    assert [(r.units, r.gain, r.term) for r in report.rows] == [(D("30"), D("450"), "STCG")]
    assert report.incomplete_rows == []


def test_harvesting_skips_a_known_lot_when_unknown_pool_units_may_be_older():
    b = Book(as_of="2026-06-01")
    acc = b.account("A1", kind="demat")
    other = b.account("A2", kind="demat")
    inst = b.instrument()
    b.event("BUY", "2024-01-10", "30", "300", acc=acc, inst=inst, price="10")
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "100",
        "2000",
        acc=other,
        inst=inst,
        price="20",
        detail=OPEN_UNKNOWN,
        statement_units="100",
    )
    b.price(inst, "2026-06-01", "25")
    rep = replay_lots(b.ledger())
    res = tax_harvesting(b.ledger(), "2026-27", PAN, replay=rep)
    assert res.gain_suggestions == []
    assert res.loss_suggestions == []
    assert any(
        r.code == PURCHASE_DATE_UNKNOWN
        for e in res.left_out
        for r in e.reasons
    )


def test_full_history_portfolio_is_unchanged():
    b = Book()
    acc = b.account("A1", kind="demat")
    inst = b.instrument()
    b.event("BUY", "2024-01-10", "30", "300", acc=acc, inst=inst, price="10")
    b.event("BUY", "2025-02-01", "20", "500", acc=acc, inst=inst, price="25")
    b.event("SELL", "2025-06-01", "50", "1500", acc=acc, inst=inst, price="30")
    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    # 30 * (30 - 10) = 600 + 20 * (30 - 25) = 100 => 700 STCG
    assert [(r.units, r.gain, r.term) for r in report.rows] == [
        (D("30"), D("600"), "LTCG"),
        (D("20"), D("100"), "STCG"),
    ]
    assert report.incomplete_rows == []


# --------------------------------------------------------------------------------------
# Web API, MCP, Data Health, Overview, exports and entering the old units' date and cost
# --------------------------------------------------------------------------------------

import asyncio  # noqa: E402
import json  # noqa: E402
import sqlite3  # noqa: E402
from pathlib import Path  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from chavanni.core.config import Config  # noqa: E402
from chavanni.core.db.connect import connect_rw, write_tx  # noqa: E402
from chavanni.core.db.migrate import migrate  # noqa: E402
from chavanni.core.ingest.pipeline import commit_import, preview_import  # noqa: E402
from chavanni.core.ledger_export import export_ledger_archive  # noqa: E402
from chavanni.core.pans import pan_ids  # noqa: E402
from chavanni.mcp.server import create_mcp_server  # noqa: E402
from chavanni.web.app import create_app  # noqa: E402
from chavanni.web.auth import create_session, session_cookie_name  # noqa: E402

ORIGIN = {"Origin": "https://localhost"}
ISIN = "INE040A01034"


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _client(cfg: Config, conn: sqlite3.Connection) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _mcp(cfg: Config, tool: str, args: dict) -> dict:
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    out = sc.get("result", sc)
    assert isinstance(out, dict)
    return out


def _pid(conn: sqlite3.Connection) -> str:
    return pan_ids(conn)[PAN]


def _direct_account(conn, kind: str, institution: str, external_id: str) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, "
                "holding_pattern, owner_confirmed_at, status, created_at) "
                "VALUES (?, ?, ?, ?, 'single', '2026-01-01', 'active', '2026-01-01')",
                (kind, institution, external_id, PAN),
            ).lastrowid
        )


def _direct_instrument(conn) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, exchange, name) VALUES "
                "('equity', ?, 'NSE', 'Issue 129 Ltd')",
                (ISIN,),
            ).lastrowid
        )


def _direct_event(
    conn,
    *,
    event_type: str,
    account_id: int,
    instrument_id: int,
    trade_date: str,
    quantity: str,
    amount: str,
    price: str,
    detail: dict | None = None,
    statement_units: str | None = None,
) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind, import_file_id,
                    dedup_key, occurrence_index, detail, created_at, origin
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, '0', 'INR', 'manual', NULL, ?, 0, ?, '2026-01-01', 'manual:test')
                """,
                (
                    event_type,
                    account_id,
                    instrument_id,
                    trade_date,
                    quantity,
                    price,
                    amount,
                    f"{event_type}-{trade_date}-{quantity}",
                    json.dumps(detail or {}),
                ),
            ).lastrowid
        )


def _price(conn, instrument_id: int, day: str, price: str) -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', ?)",
            (instrument_id, day, price),
        )


def _seed_issue_129_db(tmp_path: Path) -> tuple[Config, sqlite3.Connection, int, int]:
    cfg, conn = _setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2019-01-01')",
            (PAN,),
        )
    broker = _direct_account(conn, "broker", "Zerodha", "Z129")
    demat = _direct_account(conn, "demat", "CDSL", "1208160099990129")
    inst = _direct_instrument(conn)
    _direct_event(
        conn,
        event_type="BUY",
        account_id=broker,
        instrument_id=inst,
        trade_date="2025-06-01",
        quantity="30",
        amount="300",
        price="10",
    )
    opening_id = _direct_event(
        conn,
        event_type="OPENING_LOT",
        account_id=demat,
        instrument_id=inst,
        trade_date="2026-03-31",
        quantity="100",
        amount="2000",
        price="20",
        detail=OPEN_UNKNOWN,
        statement_units="100",
    )
    _direct_event(
        conn,
        event_type="SELL",
        account_id=broker,
        instrument_id=inst,
        trade_date="2026-05-01",
        quantity="50",
        amount="1250",
        price="25",
    )
    _price(conn, inst, "2026-06-01", "25")
    return cfg, conn, inst, opening_id


def test_api_mcp_health_overview_and_csv_show_no_known_gain_until_fixed(tmp_path: Path) -> None:
    cfg, conn, inst, opening_id = _seed_issue_129_db(tmp_path)
    pid = _pid(conn)
    with _client(cfg, conn) as client:
        g = client.get(f"/api/gains?fy=2026-27&pan_id={pid}").json()
        assert g["rows"] == []
        assert g["totals_complete"] is False and g["excluded_sales_count"] == 1
        assert g["stcg_111a_gain"] == "0.00" and g["ltcg_112a_gain"] == "0.00"
        assert g["ltcg_112a_headroom"] is None
        assert sum(Decimal(r["units"]) for r in g["incomplete_rows"]) == D("50")
        for row in g["incomplete_rows"]:
            assert row["actual_cost"] is None and row["acq_date"] is None and row["term"] is None
            assert {"cost_unknown", "purchase_date_unknown"} <= set(row["quality_reasons"])
            assert "purchase date" in row["quality_note"].lower() and "cost" in row["quality_note"].lower()
            assert row["lot_event"]["id"] == opening_id
            assert row["event_id"] == opening_id
            assert row["quality"]["state"] == "unknown"
        # No row says a gain of 450 (30 * (25 - 10)) as known.
        assert "450" not in json.dumps(g)

        csv_resp = client.get(f"/api/gains/schedule-112a.csv?fy=2026-27&pan_id={pid}")
        assert csv_resp.status_code == 200
        assert csv_resp.headers["X-Chavanni-Excluded-Sales"] == "1"
        csv_text = csv_resp.text
        assert "Needs cost and purchase date" in csv_text
        assert "450" not in csv_text

        h = client.get(f"/api/gains/harvest?fy=2026-27&pan_id={pid}").json()
        assert h["gain_suggestions"] == [] and h["loss_suggestions"] == []
        assert h["excluded_sales_count"] == 1 and h["ltcg_112a_headroom"] is None

        notes = client.get(f"/api/overview?pan_id={pid}").json()["risk_notes"]
        unknown = next(
            n for n in notes if n["note_key"].startswith("tax:headroom_unknown:")
        )
        assert "1 sale" in unknown["body"]

        health = client.get(f"/api/data-health?pan_id={pid}").json()
        codes = {item["code"] for item in health["items"]}
        assert "purchase_date_unknown" in codes
        pdu = next(i for i in health["items"] if i["code"] == "purchase_date_unknown")
        assert pdu["count"] >= 1

        # MCP, both PAN and household scopes.
        mg = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": "2026-27", "include_rows": True})
        assert mg["rows_count"] == 0 and mg["excluded_sales_count"] == 1
        assert mg["totals_complete"] is False and mg["ltcg_112a_headroom"] is None
        assert sum(Decimal(r["units"]) for r in mg["incomplete_rows"]) == D("50")
        assert any("purchase date" in (r["note"] or "").lower() for r in mg["incomplete_rows"])
        fam = _mcp(cfg, "get_realized_gains", {"fy": "2026-27"})
        assert fam["excluded_sales_count"] == 1 and fam["totals_complete"] is False
        mh = _mcp(cfg, "get_tax_harvesting", {"pan": PAN, "fy": "2026-27"})
        assert mh["gain_suggestions"] == [] and mh["excluded_sales_count"] == 1
        assert mh["ltcg_112a_headroom"] is None
        mdh = _mcp(cfg, "get_data_health", {"pan": PAN})
        assert any(i["code"] == "purchase_date_unknown" for i in mdh["items"])

        # Enter the old units' purchase date and cost for the 70 units the statement balance added.
        r = client.patch(
            f"/api/events/{opening_id}",
            json={"amount": "1400.00", "cost_known": True, "acquired_on": "2025-07-01"},
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text

        g2 = client.get(f"/api/gains?fy=2026-27&pan_id={pid}").json()
        assert g2["incomplete_rows"] == [] and g2["totals_complete"] is True
        assert g2["excluded_sales_count"] == 0
        assert [(Decimal(r["units"]), r["gain"], r["term"]) for r in g2["rows"]] == [
            (D("30"), "450.00", "STCG"),
            (D("20"), "100.00", "STCG"),
        ]
        assert g2["stcg_111a_gain"] == "550.00"
        assert g2["ltcg_112a_headroom"] == "125000.00"
        notes2 = client.get(f"/api/overview?pan_id={pid}").json()["risk_notes"]
        assert not any(n["note_key"].startswith("tax:headroom_unknown:") for n in notes2)
        health2 = client.get(f"/api/data-health?pan_id={pid}").json()
        assert not any(i["code"] == "purchase_date_unknown" for i in health2["items"])
        mg2 = _mcp(cfg, "get_realized_gains", {"pan": PAN, "fy": "2026-27"})
        assert mg2["rows_count"] == 2 and mg2["excluded_sales_count"] == 0
        assert mg2["stcg_111a_gain"] == "550.00"

        # The ledger archive keeps the edited facts; restoring it gives the same exact figures.
        archive = export_ledger_archive(conn)
        dst, dconn = _setup(tmp_path / "restored")
        prev = preview_import(dconn, archive, "ledger.zip")
        commit_import(dconn, dst, prev, archive)
        restored = realized_gains(load_ledger(dconn), "2026-27", PAN)
        assert restored.rows and restored.stcg_111a_gain == D("550.00")
        dconn.close()
    conn.close()


def test_matched_own_transfer_and_merger_dates_are_known(tmp_path: Path) -> None:
    """Issue #129 decision 5: matched moves carry the original date, so no uncertainty is added."""
    b = Book()
    src = b.account("A1", kind="demat")
    dst = b.account("A2", kind="demat")
    inst = b.instrument()
    b.event("BUY", "2025-01-10", "30", "300", acc=src, inst=inst, price="10")
    b.event("TRANSFER_OUT", "2025-01-20", "30", "0", acc=src, inst=inst,
            detail={"cost_known": False, "acquired_known": False})
    b.event("TRANSFER_IN", "2025-01-21", "30", "0", acc=dst, inst=inst,
            detail={"cost_known": False, "acquired_known": False})
    b.event("SELL", "2025-06-01", "30", "900", acc=dst, inst=inst, price="30")
    rep = replay_lots(b.ledger())
    assert all(lot.acquired_known for lot in rep.open_lots)
    sell_matches = [m for m in rep.closed_matches if m.sell_event_type == "SELL"]
    assert [(m.units, m.cost_amount, m.acq_date, m.acquired_known) for m in sell_matches] == [
        (D("30"), D("300"), _d("2025-01-10"), True)
    ]
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    assert [(r.units, r.gain, r.term) for r in report.rows] == [(D("30"), D("600"), "STCG")]
    assert report.incomplete_rows == []


def test_statement_showing_fewer_or_no_units_before_purchase_is_known_proof():
    b = Book()
    broker = b.account("A1", kind="broker", institution="Zerodha")
    demat = b.account("A2", kind="demat", institution="CDSL")
    inst = b.instrument()
    b.event("BUY", "2025-01-10", "30", "300", acc=broker, inst=inst, price="10")
    # A statement before the known purchase showed the demat account held no units.
    b.snapshot(demat, inst, "2024-12-31", "0")
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "100",
        "2000",
        acc=demat,
        inst=inst,
        price="20",
        detail=OPEN_UNKNOWN,
        statement_units="100",
    )
    b.event("SELL", "2025-06-01", "50", "1250", acc=broker, inst=inst, price="25")
    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    assert [(r.units, r.gain) for r in report.rows] == [(D("30"), D("450"))]
    assert sum(r.units for r in report.incomplete_rows) == D("20")


def test_account_history_starting_at_first_purchase_is_known_proof():
    b = Book()
    acc = b.account("A1", kind="demat")
    inst = b.instrument()
    # History starts with the known purchase on 2025-01-10; an unknown acquisition later cannot
    # precede it.
    b.event("BUY", "2025-01-10", "30", "300", acc=acc, inst=inst, price="10")
    b.event(
        "BUY",
        "2025-03-31",
        "70",
        "700",
        acc=acc,
        inst=inst,
        price="10",
        detail={"acquired_known": False},
    )
    b.event("SELL", "2025-06-01", "50", "1250", acc=acc, inst=inst, price="25")
    rep = replay_lots(b.ledger())
    report = realized_gains(b.ledger(), FY, PAN, replay=rep)
    assert [(r.units, r.gain, r.term) for r in report.rows] == [
        (D("30"), D("450"), "STCG"),
    ]
    assert sum(r.units for r in report.incomplete_rows) == D("20")
    assert all(r.acquired_known is False for r in rep.closed_matches if r.units == D("20"))


def test_partial_uncertain_split_conserves_units_and_paise():
    b = Book()
    acc = b.account("A1", kind="demat")
    other = b.account("A2", kind="demat")
    inst = b.instrument()
    b.event(
        "BUY", "2024-01-10", "30", "300.00", acc=acc, inst=inst, price="10", fees="0.30"
    )
    b.event(
        "OPENING_LOT",
        "2025-03-31",
        "10",
        "80",
        acc=other,
        inst=inst,
        price="8",
        detail=OPEN_UNKNOWN,
        statement_units="10",
    )
    b.event(
        "SELL", "2025-06-01", "25", "626.25", acc=acc, inst=inst, price="25.05", fees="0.25"
    )
    rep = replay_lots(b.ledger())
    sell_matches = [m for m in rep.closed_matches if m.sell_event_type == "SELL"]
    assert sum(m.units for m in sell_matches) == D("25")
    # The 25 units taken from the 30-unit lot cost 25/30 of its 300.00 and 0.30 fees; the
    # 15 known + 10 uncertain split must keep every paise: 250.00, 0.25 fees, 626.25 proceeds.
    assert sum(m.cost_amount for m in sell_matches) == D("250")
    assert sum(m.allocated_acq_fees for m in sell_matches) == D("0.25")
    assert sum(m.sale_amount for m in sell_matches) == D("626.25")
    assert sum(m.allocated_sell_fees for m in sell_matches) == D("0.25")
    known = [m for m in sell_matches if m.acquired_known]
    uncertain = [m for m in sell_matches if not m.acquired_known]
    assert sum(m.units for m in known) == D("15")
    assert sum(m.units for m in uncertain) == D("10")
    assert sum(m.cost_amount for m in known) == D("150")
    assert sum(m.cost_amount for m in uncertain) == D("100")
