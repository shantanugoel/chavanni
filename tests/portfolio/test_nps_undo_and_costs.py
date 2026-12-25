"""NPS undo, carried cost, data health causes and archive round trips.

All PRANs, PANs, names, scheme codes and figures are made up.
"""

from __future__ import annotations

import csv
import io
import json
import os
import random
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.returns import portfolio_cashflows, returns_left_out, twr_and_series
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.conflicts import incoming_fingerprint, parsed_event_partners
from chavanni.core.ingest.models import ParsedEvent
from chavanni.core.ledger.engine import _replay_core, load_ledger, replay_lots
from chavanni.core.ledger.models import (
    Account,
    Instrument,
    Ledger,
    LedgerEvent,
    PanInfo,
)
from chavanni.core.ledger.moves import (
    EventPairMatches,
    _split_nps_units,
    build_matched_moves,
    order_replay_groups,
)
from chavanni.core.ledger.quality import UNMATCHED_DISPOSAL, event_facts_with_replay, event_quality
from chavanni.core.nps import validate_nps_scheme_change_events
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
PRAN = "110000000041"
TODAY = date(2026, 12, 18)
ORIGIN = {"Origin": "https://localhost"}
D = Decimal

NPS_CSV_HEADER = (
    "account,pran,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
    "scheme_code,pension_fund_manager,asset_class,nps_tier,original_acq_date,cost_known,acquired_known\n"
)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _cfg(tmp_path: Path, name: str = "a") -> Config:
    cfg = Config.load(data_dir=tmp_path / name / "data", config_dir=tmp_path / name / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg


def _client(cfg: Config) -> TestClient:
    conn = connect_rw(cfg.db_path)
    try:
        sess = create_session(conn, scope="full")
    finally:
        conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _contribute(
    client: TestClient,
    *,
    day: str,
    qty: str,
    price: str,
    scheme_code: str = "SM001003",
    asset_class: str = "E",
    name: str = "SBI NPS Scheme E Tier I",
    manager: str = "SBI Pension Funds",
    tier: str = "I",
    pan: str = PAN,
    pran: str = PRAN,
):
    amount = str((D(qty) * D(price)).quantize(D("0.01")))
    r = client.post(
        "/api/nps/contributions",
        json={
            "pan": pan,
            "pran": pran,
            "tier": tier,
            "scheme_code": scheme_code,
            "pension_fund_manager": manager,
            "asset_class": asset_class,
            "name": name,
            "trade_date": day,
            "quantity": qty,
            "price": price,
            "amount": amount,
            "fees": "0",
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    return r.json()


def _change(
    client: TestClient,
    *,
    from_instrument_id: int,
    units_out: str,
    units_in: str | None = None,
    day: str = "2026-01-10",
    to_scheme_code: str = "SM001007",
    to_asset_class: str = "C",
    to_tier: str = "I",
    to_manager: str = "SBI Pension Funds",
    confirm_shortfall: bool = False,
):
    if units_in is None:
        units_in = units_out
    return client.post(
        "/api/nps/scheme-changes",
        json={
            "pan": PAN,
            "pran": PRAN,
            "from_instrument_id": from_instrument_id,
            "trade_date": day,
            "units_out": units_out,
            "units_in": units_in,
            "to_scheme_code": to_scheme_code,
            "to_pension_fund_manager": to_manager,
            "to_asset_class": to_asset_class,
            "to_tier": to_tier,
            "confirm_shortfall": confirm_shortfall,
        },
        headers=ORIGIN,
    )


def _set_nav(client: TestClient, instrument_id: int, price: str = "25", day: str = "2026-12-18") -> None:
    r = client.post(
        f"/api/nps/schemes/{instrument_id}/nav",
        json={"as_of": day, "price": price},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text


def _holdings(client: TestClient) -> dict[int, dict[str, Any]]:
    return {h["instrument_id"]: h for h in client.get("/api/holdings").json() if h["kind"] == "nps"}


def _events(client: TestClient) -> list[dict[str, Any]]:
    return client.get("/api/events?limit=5000").json()


def _csv_import(
    client: TestClient,
    text: str,
    name: str,
    *,
    resolution: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    r = client.post(
        "/api/imports/preview",
        files={"file": (name, text.encode(), "text/csv")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    preview = r.json()
    payload: dict[str, Any] = {
        "preview_token": preview["preview_token"],
        "pan_confirmations": {u["account_key"]: PAN for u in preview["unconfirmed_accounts"]},
    }
    if resolution:
        payload["conflict_resolutions"] = {
            str(d["row_index"]): resolution
            for d in preview["diff_events"]
            if d["status"] == "conflict"
        }
    r = client.post("/api/imports/commit", json=payload, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.json(), preview


def _csv_row(
    *,
    scheme_code: str,
    name: str,
    manager: str,
    asset_class: str,
    event_type: str,
    day: str,
    qty: str,
    price: str,
    amount: str,
    fees: str = "0",
    original_acq_date: str = "",
    cost_known: str = "",
    acquired_known: str = "",
) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(
        [
            PRAN,
            "",
            PAN,
            "nps",
            "",
            "",
            name,
            event_type,
            day,
            qty,
            price,
            amount,
            fees,
            scheme_code,
            manager,
            asset_class,
            "I",
            original_acq_date,
            cost_known,
            acquired_known,
        ]
    )
    return buf.getvalue()


def _archive_roundtrip(client: TestClient, tmp_path: Path, name: str) -> None:
    r = client.get("/api/export/ledger.zip")
    assert r.status_code == 200, r.text
    src = client.get("/api/holdings").json()
    src_nps = sorted(
        (h["ticker"], h["units"], h["cost_basis"], h["market_value"], h["cost_unknown_units"])
        for h in src
        if h["kind"] == "nps"
    )
    dst = _cfg(tmp_path, name)
    dclient = _client(dst)
    r = dclient.post(
        "/api/imports/preview",
        files={"file": ("ledger.zip", r.content, "application/zip")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    prev = r.json()
    r = dclient.post(
        "/api/imports/commit",
        json={"preview_token": prev["preview_token"], "pan_confirmations": {}},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    got = dclient.get("/api/holdings").json()
    got_nps = sorted(
        (h["ticker"], h["units"], h["cost_basis"], h["market_value"], h["cost_unknown_units"])
        for h in got
        if h["kind"] == "nps"
    )
    assert got_nps == src_nps


# ----------------------------------------------------------------------------------------------
# Point 1: undo covers both schemes of a chain
# ----------------------------------------------------------------------------------------------


def test_undo_replay_replacement_with_scheme_change_keeps_both_schemes(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(client, day="2025-08-11", qty="100", price="20")
    inst_e = first["instrument_id"]
    csv_text = NPS_CSV_HEADER + _csv_row(
        scheme_code="SM001003", name="SBI NPS Scheme E Tier I", manager="SBI Pension Funds",
        asset_class="E", event_type="BUY", day="2025-08-11", qty="100", price="40", amount="4000",
    ) + _csv_row(
        scheme_code="SM001004", name="SBI NPS Scheme C Tier I", manager="SBI Pension Funds",
        asset_class="C", event_type="BUY", day="2025-04-10", qty="50", price="30", amount="1500",
    )
    res, preview = _csv_import(client, csv_text, "replace.csv", resolution="replace_existing")
    assert any(d["status"] == "conflict" for d in preview["diff_events"])
    imported = int(res["import_file_id"])
    inst_c = next(
        h["instrument_id"] for h in _holdings(client).values() if h["ticker"] == "SM001004"
    )
    ch = _change(
        client,
        from_instrument_id=inst_e,
        to_scheme_code="SM001004",
        to_asset_class="C",
        units_out="60",
        units_in="60",
        day="2025-08-11",
    )
    assert ch.status_code == 200, ch.text
    _set_nav(client, inst_e)
    _set_nav(client, inst_c)
    r = client.post(f"/api/imports/{imported}/reverse", json={}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert h[inst_e]["units"] == "40.0000"
    assert h[inst_e]["cost_basis"] == "800.00"
    assert h[inst_c]["units"] == "60.0000"
    assert h[inst_c]["cost_basis"] == "1200.00"
    assert h[inst_e]["market_value"] == "1000.00"
    assert h[inst_c]["market_value"] == "1500.00"
    assert D(h[inst_e]["cost_basis"]) + D(h[inst_c]["cost_basis"]) == D("2000")
    _archive_roundtrip(client, tmp_path, "archive_after_undo")


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_undo_of_chained_change_files_works_in_either_order(tmp_path: Path, order: tuple[int, int]) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(client, day="2025-01-01", qty="100", price="20")
    inst_e = first["instrument_id"]
    file1 = NPS_CSV_HEADER + _csv_row(
        scheme_code="SM001003", name="SBI NPS Scheme E Tier I", manager="SBI Pension Funds",
        asset_class="E", event_type="TRANSFER_OUT", day="2025-06-01", qty="50", price="0", amount="0",
    ) + _csv_row(
        scheme_code="SM001004", name="SBI NPS Scheme C Tier I", manager="SBI Pension Funds",
        asset_class="C", event_type="TRANSFER_IN", day="2025-06-01", qty="50", price="0", amount="0",
    )
    file2 = NPS_CSV_HEADER + _csv_row(
        scheme_code="SM001004", name="SBI NPS Scheme C Tier I", manager="SBI Pension Funds",
        asset_class="C", event_type="TRANSFER_OUT", day="2025-07-01", qty="50", price="0", amount="0",
    ) + _csv_row(
        scheme_code="SM001005", name="HDFC NPS Scheme G Tier I", manager="HDFC Pension Funds",
        asset_class="G", event_type="TRANSFER_IN", day="2025-07-01", qty="50", price="0", amount="0",
    )
    r1, _ = _csv_import(client, file1, "one.csv")
    r2, _ = _csv_import(client, file2, "two.csv")
    imports = [int(r1["import_file_id"]), int(r2["import_file_id"])]
    for h in _holdings(client).values():
        _set_nav(client, h["instrument_id"])
    for step, which in enumerate(order):
        r = client.post(f"/api/imports/{imports[which]}/reverse", json={}, headers=ORIGIN)
        assert r.status_code == 200, (step, which, r.text)
        _archive_roundtrip(client, tmp_path, f"chain_{order[0]}_{order[1]}_{step}")
    h = _holdings(client)
    assert list(h) == [inst_e]
    assert h[inst_e]["units"] == "100.0000"
    assert h[inst_e]["cost_basis"] == "2000.00"
    # Only the manual contribution is active.
    active = [e for e in _events(client) if not e.get("nps_scheme_change")]
    assert len(active) == 1 and active[0]["event_type"] == "BUY"


def test_archive_export_import_ignores_fully_reversed_changes(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _contribute(client, day="2025-01-01", qty="100", price="20")["instrument_id"]
    ch = _change(client, from_instrument_id=inst, units_out="60", units_in="60")
    assert ch.status_code == 200, ch.text
    rows = [e for e in _events(client) if e.get("nps_scheme_change")]
    r = client.request("DELETE", f"/api/events/{rows[0]['id']}", json={"confirm_shortfall": True}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    _archive_roundtrip(client, tmp_path, "reversed_archive")


# ----------------------------------------------------------------------------------------------
# Point 2: no rounding remainder
# ----------------------------------------------------------------------------------------------


def test_two_full_changes_with_fractional_units_keep_cost_known(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(client, day="2025-01-01", qty="77.3276", price="36.34")
    inst_a = first["instrument_id"]
    _contribute(client, day="2025-02-01", qty="149.87", price="43.73")
    _contribute(client, day="2025-03-01", qty="244.9311", price="37.28")
    ch1 = _change(client, from_instrument_id=inst_a, units_out="472.1287", units_in="586.8077", day="2026-01-10")
    assert ch1.status_code == 200, ch1.text
    inst_b = ch1.json()["to_instrument_id"]
    ch2 = _change(client, from_instrument_id=inst_b, units_out="586.8077", units_in="790.7041", day="2026-02-10", to_scheme_code="SM001008", to_asset_class="G")
    assert ch2.status_code == 200, ch2.text
    inst_c = ch2.json()["to_instrument_id"]
    for iid in (inst_a, inst_b, inst_c):
        _set_nav(client, iid)
    h = _holdings(client)
    assert inst_a not in h
    assert inst_b not in h
    assert h[inst_c]["units"] == "790.7041"
    assert h[inst_c]["cost_basis"] == "18494.93"
    assert h[inst_c]["cost_unknown_units"] == "0.0000"
    assert h[inst_c]["cost_known"] is True
    assert h[inst_c]["quality"]["reasons"] == [] or not any(
        r["code"] in ("cost_unknown", "purchase_date_unknown", "unmatched_disposal")
        for r in h[inst_c]["quality"]["reasons"]
    )
    dh = client.get("/api/data-health").json()
    bad = [
        i for i in dh["items"]
        if i["subject_kind"] == "instrument"
        and i["code"] in ("cost_unknown", "purchase_date_unknown", "unmatched_disposal", "disposal_value_unknown")
    ]
    assert bad == []
    for ev in _events(client):
        if ev.get("nps_scheme_change"):
            assert "cost_unknown" not in ev["quality_reasons"]
            assert "purchase_date_unknown" not in ev["quality_reasons"]
            assert ev["quality"]["label"] not in ("Cost & date unknown", "Transfer value unknown")


def _nps_direct_ledger(
    contributions: list[tuple[int, date, Decimal, Decimal]],
    changes: list[tuple[int, int, date, Decimal, Decimal, str]],
    *,
    accounts: int = 3,
) -> tuple[Ledger, Decimal]:
    """Build a small pure NPS ledger with contributions and no-cost scheme change pairs."""
    pans = {PAN: PanInfo(pan=PAN, label="Test", is_primary=True, pan_id="p1")}
    accs: dict[int, Account] = {}
    for i in range(1, accounts + 1):
        accs[i] = Account(
            id=i,
            kind="nps",
            institution="NPS Tier I",
            external_id=PRAN,
            owner_pan=PAN,
            holding_pattern="single",
            owner_confirmed_at=None,
            status="active",
            superseded_by=None,
        )
    insts: dict[int, Instrument] = {}
    for i in range(1, accounts + 1):
        insts[i] = Instrument(
            id=i,
            kind="nps",
            isin=None,
            amfi_code=None,
            ticker=f"SM{i:06d}",
            exchange=None,
            name=f"Scheme {i}",
            amc="Test Manager",
            category="NPS",
            sub_category="Tier I",
            plan_type=None,
            option_type=None,
            sector=None,
            market_cap=None,
            ter=None,
            currency="INR",
            metadata={
                "scheme_code": f"SM{i:06d}",
                "pension_fund_manager": "Test Manager",
                "asset_class": "E",
                "tier": "I",
            },
        )
    events: list[LedgerEvent] = []
    next_id = 1
    paid = D("0")

    def add(
        etype: str,
        iid: int,
        day: date,
        qty: Decimal,
        amount: Decimal,
        detail: dict[str, object],
    ) -> None:
        nonlocal next_id
        events.append(
            LedgerEvent(
                id=next_id,
                event_type=etype,
                account_id=iid,
                instrument_id=iid,
                trade_date=day,
                settle_date=None,
                quantity=qty,
                price=(amount / qty if qty else D("0")),
                amount=amount,
                fees=D("0"),
                currency="INR",
                related_event_id=None,
                source_kind="manual",
                import_file_id=None,
                dedup_key=f"d{next_id}",
                occurrence_index=0,
                detail=detail,
            )
        )
        next_id += 1

    for iid, day, qty, amount in contributions:
        paid += amount
        add("BUY", iid, day, qty, amount, {"nps_contribution": True})
    for src, dst, day, out_u, in_u, cid in changes:
        detail = {
            "nps_scheme_change": True,
            "change_id": cid,
            "from_scheme_code": f"SM{src:06d}",
            "to_scheme_code": f"SM{dst:06d}",
            "to_instrument_id": dst,
            "to_tier": "I",
        }
        add("TRANSFER_OUT", src, day, out_u, D("0"), dict(detail))
        add("TRANSFER_IN", dst, day, in_u, D("0"), {**detail, "from_instrument_id": src})
    ledger = Ledger(
        as_of=TODAY,
        pans=pans,
        accounts=accs,
        instruments=insts,
        events=events,
        corporate_actions={},
        prices_by_inst={},
        scheme_classes={},
        nav_2018={},
        snapshots=[],
        mf_holdings={},
        import_latest_dates={},
    )
    return ledger, paid


def test_shared_credit_keeps_each_debits_coverage_and_quality() -> None:
    day = date(2025, 2, 1)
    ledger, _ = _nps_direct_ledger(
        [(1, date(2025, 1, 1), D("2"), D("20")), (2, date(2025, 1, 2), D("5"), D("80"))],
        [(1, 3, day, D("3"), D("4"), "a"), (2, 3, day, D("5"), D("6"), "b")],
    )
    # Replay valid pairs, then exercise the shared-credit index without enabling new imports.
    slices = {}
    replay, _ = _replay_core(ledger, TODAY, None, nps_slice_sink=slices)
    first, credit, second, _ = ledger.events[-4:]
    links = EventPairMatches(
        out_to_in={first.id: credit.id, second.id: credit.id},
        kinds={first.id: "nps_scheme_change", second.id: "nps_scheme_change"},
    )
    assert links.in_to_outs[credit.id] == (first.id, second.id)
    events = {ev.id: ev for ev in ledger.events}
    groups = {(i, PAN): [(None, [(i, i)])] for i in (3, 1, 2)}
    assert order_replay_groups(groups, links, events)[-1] == (3, PAN)
    moves = build_matched_moves(links, events, slices, True)
    assert [(m.covered_units, m.cost_known) for m in moves] == [(D("2"), False), (D("5"), True)]
    for order in (moves, moves[::-1]):
        facts = event_facts_with_replay(ledger, credit, replace(replay, matched_moves=order))
        assert not facts.cost_known and not facts.acquired_known


def test_change_fingerprint_follows_all_other_rows_not_their_order_or_generated_id() -> None:
    credit = ParsedEvent(
        "account", "C", "TRANSFER_IN", TODAY, None, D("4"), D("0"), D("0"),
        detail={"nps_scheme_change": True, "change_id": "a"},
    )
    first = replace(credit, instrument_key="E", event_type="TRANSFER_OUT")
    second = replace(first, instrument_key="G")

    def fingerprint(*rows: ParsedEvent, cid: str = "a") -> str:
        events = [replace(ev, detail={**ev.detail, "change_id": cid}) for ev in (credit, *rows)]
        partners = parsed_event_partners(events)
        return incoming_fingerprint(events[0], partners=partners[id(events[0])])

    original = fingerprint(first, second)
    assert original == fingerprint(second, first, cid="b")
    assert original != fingerprint(replace(first, quantity=D("3")), second)
    assert original != fingerprint(first, replace(second, quantity=D("5")))
    assert original != fingerprint(first)


def test_legacy_pair_needs_no_identity_but_new_changes_do() -> None:
    debit = {
        "kind": "nps", "event_type": "TRANSFER_OUT", "quantity": "2",
        "instrument_id": 1, "trade_date": "2025-02-01",
        "detail": {"nps_scheme_change": True, "change_id": "change"},
    }
    credit = {**debit, "event_type": "TRANSFER_IN", "instrument_id": 3, "quantity": "4"}
    validate_nps_scheme_change_events([debit, credit])
    with pytest.raises(ValueError):
        validate_nps_scheme_change_events([debit, {**debit, "instrument_id": 2}, credit])
    with pytest.raises(ValueError):
        validate_nps_scheme_change_events([debit, {**credit, "trade_date": "2025-02-02"}])


def test_grouped_credit_limits_unknown_cost_to_missing_units() -> None:
    day = date(2025, 2, 1)
    ledger, _ = _nps_direct_ledger(
        [(1, date(2025, 1, 1), D("2"), D("20")), (2, date(2025, 1, 2), D("5"), D("80"))],
        [(1, 3, day, D("3"), D("10"), "a")],
    )
    first, credit = ledger.events[-2:]
    first.detail["change_amount"] = "60"
    credit.detail["change_amount"] = "100"
    second = replace(
        first, id=credit.id + 1, account_id=2, instrument_id=2, quantity=D("5"),
        detail={**first.detail, "change_amount": "40"},
    )
    ledger.events.insert(-1, second)
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == 3]
    assert sorted((lot.remaining_units, lot.remaining_cost) for lot in lots if lot.cost_known) == [
        (D("4"), D("20")), (D("4"), D("80")),
    ]
    assert [lot.remaining_units for lot in lots if not lot.cost_known] == [D("2")]
    assert not event_facts_with_replay(ledger, credit, rep).cost_known


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_grouped_chains_keep_lots_distinct_and_sell_oldest_first(order: tuple[int, int]) -> None:
    ledger, _ = _nps_direct_ledger(
        [
            (2, date(2025, 1, 1), D("10"), D("100")),
            (1, date(2025, 1, 2), D("10"), D("200")),
            (3, date(2025, 1, 3), D("10"), D("400")),
        ],
        [], accounts=7,
    )

    def move(day: int, sources: list[tuple[int, int]], dest: int) -> None:
        total = sum(qty for _, qty in sources)
        for iid, qty in [*sources, (dest, total)]:
            ledger.events.append(replace(
                ledger.events[0], id=len(ledger.events) + 1, account_id=iid, instrument_id=iid,
                event_type="TRANSFER_IN" if iid == dest else "TRANSFER_OUT",
                trade_date=date(2025, 2, day), quantity=D(qty), price=D(0), amount=D(0),
                detail={"change_id": str(day), "nps_scheme_change": True, "change_amount": str(qty)},
            ))

    move(1, [(i, 5) for i in order], 4)
    move(2, [(4, 10), (3, 5)], 5)
    move(3, [(5, 15)], 6)
    move(4, [(6, 5)], 7)
    lots = [lot for lot in replay_lots(ledger).open_lots if lot.instrument_id in (6, 7)]
    assert sorted((lot.instrument_id, lot.acq_date.day, lot.remaining_cost) for lot in lots) == [
        (6, 2, D("100")), (6, 3, D("200")), (7, 1, D("50")),
    ]


def test_tiny_credit_keeps_each_purchase_date_and_cost() -> None:
    ledger, _ = _nps_direct_ledger(
        [(1, date(2025, 1, i), D("1"), D(i)) for i in (1, 2)],
        [(1, 2, date(2025, 2, 1), D("2"), D("0.00000001"), "small")],
    )
    lots = replay_lots(ledger).open_lots
    assert sorted((lot.acq_date.day, lot.remaining_cost) for lot in lots) == [(1, D(1)), (2, D(2))]
    assert sum(lot.remaining_units for lot in lots) == D("0.00000001")


def test_full_move_leaves_no_units_when_the_smallest_share_leaves_last() -> None:
    small, large = _split_nps_units(D("13"), [D("0.0001"), D("133000")])
    assert 0 < small < D("0.00000001")
    assert D("13") - large - small == 0


def test_grouped_csv_carries_purchases_and_links_returns_across_gap(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(client, day="2025-01-01", qty="2", price="10")["instrument_id"]
    _contribute(client, day="2025-01-02", qty="6", price="10")
    second = _contribute(
        client, day="2025-01-03", qty="6", price="20", scheme_code="SM001004",
        asset_class="C", name="SBI NPS Scheme C Tier I",
    )["instrument_id"]
    text = NPS_CSV_HEADER.rstrip("\n") + ",change_id,change_amount\n"
    for code, asset, kind, day, units, rupees in [
        ("SM001005", "G", "TRANSFER_IN", "2025-02-05", "16", "160"),
        ("SM001003", "E", "TRANSFER_OUT", "2025-02-01", "6", "60"),
        ("SM001004", "C", "TRANSFER_OUT", "2025-02-02", "5", "100"),
    ]:
        row = _csv_row(
            scheme_code=code, name=f"SBI NPS Scheme {asset} Tier I", manager="SBI Pension Funds",
            asset_class=asset, event_type=kind, day=day, qty=units, price="0", amount="0",
        )
        text += row.rstrip("\n") + f",move,{rupees}\n"
    # Resolve the PAN from the existing PRAN during preview, not during parsing.
    _csv_import(client, text.replace(PAN, ""), "change.csv")
    dest = next(i for i in _holdings(client) if i not in (first, second))
    for iid, nav in [(first, "10"), (second, "20"), (dest, "10")]:
        _set_nav(client, iid, nav, "2025-01-31" if iid != dest else "2025-02-05")
    conn = connect_rw(cfg.db_path)
    try:
        ledger = load_ledger(conn)
    finally:
        conn.close()
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == dest]
    assert len({lot.lot_id for lot in lots}) == 3
    assert sorted((lot.acq_date, lot.remaining_units, lot.remaining_cost) for lot in lots) == [
        (date(2025, 1, 1), D("2"), D("20")),
        (date(2025, 1, 2), D("4"), D("40")),
        (date(2025, 1, 3), D("10"), D("100")),
    ]
    assert sum(lot.remaining_cost for lot in rep.open_lots) == D("200")
    start = date(2025, 1, 31)
    for end in (date(2025, 2, 3), date(2025, 2, 6)):
        series = twr_and_series(ledger, start, end)
        values = {p.as_of: p.portfolio_value for p in series.points}
        assert values[date(2025, 2, 1)] == D("140")
        assert values[date(2025, 2, 2)] == D("40")
        assert values[end] == (D("40") if end.day == 3 else D("200"))
        assert all(p.twr_pct == 0 for p in series.points)
    assert not any(d.month == 2 for d, _ in portfolio_cashflows(ledger))
    exported = csv.DictReader(io.StringIO(client.get("/api/export/ledger.csv").text))
    assert sorted(r["change_amount"] for r in exported if r["change_id"]) == ["100.00", "160.00", "60.00"]
    _archive_roundtrip(client, tmp_path, "restored")


def test_random_full_and_partial_changes_never_lose_known_cost() -> None:
    rng = random.Random(41)
    for case in range(120):
        n_acc = 3
        contribs: list[tuple[int, date, Decimal, Decimal]] = []
        available = {i: D("0") for i in range(1, n_acc + 1)}
        day0 = date(2025, 1, 1)
        paid = D("0")
        for _ in range(rng.randint(2, 4)):
            iid = rng.randint(1, n_acc)
            qty = (D(rng.randint(100000, 9000000)) / D("10000")).quantize(D("0.0001"))
            price = D(rng.randint(1000, 9000)) / D("100")
            amount = (qty * price).quantize(D("0.01"))
            contribs.append((iid, day0 + timedelta(days=rng.randint(0, 20)), qty, amount))
            available[iid] += qty
            paid += amount
        changes: list[tuple[int, int, date, Decimal, Decimal, str]] = []
        for c in range(rng.randint(2, 4)):
            srcs = [iid for iid in range(1, n_acc + 1) if available[iid] > D("0")]
            if not srcs:
                break
            src = rng.choice(srcs)
            dst = rng.choice([i for i in range(1, n_acc + 1) if i != src])
            full = rng.random() < 0.5
            if full:
                out_u = available[src]
            else:
                out_u = (available[src] * D(rng.randint(1000, 9000)) / D("10000")).quantize(D("0.0001"))
                if out_u <= D("0"):
                    out_u = available[src]
            ratio = D(rng.randint(80, 130)) / D("100")
            in_u = (out_u * ratio).quantize(D("0.0001"))
            if in_u <= D("0"):
                in_u = out_u
            available[src] -= out_u
            available[dst] += in_u
            day = day0 + timedelta(days=30 + c * 10 + rng.randint(0, 5))
            changes.append((src, dst, day, out_u, in_u, f"c{case}-{c}"))
        ledger, expected_paid = _nps_direct_ledger(contribs, changes)
        rep = replay_lots(ledger)
        assert not rep.unmatched_disposals, (case, changes, rep.unmatched_disposals)
        assert rep.open_lots
        assert all(lot.cost_known and lot.acquired_known for lot in rep.open_lots), (case, changes)
        total = sum((lot.remaining_cost for lot in rep.open_lots), D("0"))
        assert total == expected_paid == paid, (
            case, total, paid, contribs, changes
        )
        left = returns_left_out(ledger, rep)
        assert not any(UNMATCHED_DISPOSAL in codes for codes in left.reasons.values()), (case, left)
        for ev in ledger.events:
            if ev.detail.get("nps_scheme_change"):
                assert event_quality(ledger, ev, replay=rep).reasons == (), (case, ev.id)


# ----------------------------------------------------------------------------------------------
# Point 3: Data Health follows the replay
# ----------------------------------------------------------------------------------------------


def test_data_health_and_ledger_labels_follow_carried_scheme_change(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(client, day="2025-01-01", qty="100", price="20")
    inst_e = first["instrument_id"]
    ch = _change(client, from_instrument_id=inst_e, units_out="60", units_in="60")
    assert ch.status_code == 200, ch.text
    inst_c = ch.json()["to_instrument_id"]
    _set_nav(client, inst_e)
    _set_nav(client, inst_c)
    scheme_rows = [e for e in _events(client) if e.get("nps_scheme_change")]
    assert len(scheme_rows) == 2
    by_type = {e["event_type"]: e for e in scheme_rows}
    assert by_type["TRANSFER_IN"]["cost_known"] is True
    assert by_type["TRANSFER_IN"]["acquired_known"] is True
    assert by_type["TRANSFER_IN"]["quality_reasons"] == []
    assert by_type["TRANSFER_IN"]["quality"]["state"] == "exact"
    assert by_type["TRANSFER_OUT"]["quality"]["state"] == "exact"
    dh = client.get("/api/data-health").json()
    bad_codes = {"cost_unknown", "purchase_date_unknown", "disposal_value_unknown"}
    bad = [
        i for i in dh["items"]
        if i["subject_kind"] == "instrument" and i["code"] in bad_codes
    ]
    assert bad == []
    assert not any(
        i["code"] == "unmatched_disposal" and i["subject_kind"] == "instrument"
        for i in dh["items"]
    )


def test_partial_missing_units_show_one_actionable_cause_in_data_health(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(
        client,
        day="2025-01-01",
        qty="50",
        price="20",
        name="Old NPS Scheme",
    )
    inst_e = first["instrument_id"]
    ch = _change(
        client,
        from_instrument_id=inst_e,
        units_out="60",
        units_in="60",
        day="2026-01-10",
        to_scheme_code="SM001004",
        to_asset_class="C",
        confirm_shortfall=True,
    )
    assert ch.status_code == 200, ch.text
    inst_c = ch.json()["to_instrument_id"]
    _set_nav(client, inst_e)
    _set_nav(client, inst_c)
    dh = client.get("/api/data-health").json()
    cause_codes = {
        "cost_unknown",
        "purchase_date_unknown",
        "disposal_value_unknown",
        "unmatched_disposal",
    }
    causes = [
        i for i in dh["items"]
        if i["subject_kind"] == "instrument" and i["code"] in cause_codes
    ]
    assert len(causes) == 1, causes
    item = causes[0]
    assert "Old NPS Scheme" in (item.get("detail") or "")
    assert "contribution" in (item.get("detail") or "").lower()
    assert item.get("link_path") and "edit_event" not in item["link_path"]
    assert item.get("link_label")
    scheme_rows = [e for e in _events(client) if e.get("nps_scheme_change")]
    for row in scheme_rows:
        assert row["quality"]["label"] not in ("Cost & date unknown", "Transfer value unknown")
        assert "cost_unknown" not in row["quality_reasons"]
        assert "purchase_date_unknown" not in row["quality_reasons"]
        assert "disposal_value_unknown" not in row["quality_reasons"]


def test_own_account_transfer_event_quality_follows_replay() -> None:
    pans = {PAN: PanInfo(pan=PAN, label="Test", is_primary=True, pan_id="p1")}
    accs = {
        1: Account(1, "demat", "CDSL", "A1", PAN, "single", None, "active", None),
        2: Account(2, "demat", "CDSL", "A2", PAN, "single", None, "active", None),
    }
    inst = Instrument(
        1, "equity", "INE009A01021", None, "INFY", "NSE", "Infosys Ltd", None,
        "Equity", "IT", None, None, None, "Large Cap", None, "INR", {},
    )
    events = [
        LedgerEvent(1, "BUY", 1, 1, date(2025, 1, 1), None, D("100"), D("10"), D("1000"), D("0"), "INR", None, "manual", None, "d1", 0, {}),
        LedgerEvent(2, "TRANSFER_OUT", 1, 1, date(2025, 2, 1), None, D("100"), D("0"), D("0"), D("0"), "INR", None, "manual", None, "d2", 0, {}),
        LedgerEvent(3, "TRANSFER_IN", 2, 1, date(2025, 2, 1), None, D("100"), D("0"), D("0"), D("0"), "INR", None, "manual", None, "d3", 0, {}),
    ]
    ledger = Ledger(
        as_of=TODAY, pans=pans, accounts=accs, instruments={1: inst}, events=events,
        corporate_actions={}, prices_by_inst={}, scheme_classes={}, nav_2018={}, snapshots=[],
        mf_holdings={}, import_latest_dates={},
    )
    rep = replay_lots(ledger)
    assert rep.matched_moves and rep.matched_moves[0].cost_known
    for ev in events[1:]:
        q = event_quality(ledger, ev, replay=rep)
        assert q.reasons == (), (ev.event_type, q)


# ----------------------------------------------------------------------------------------------
# Point 4: a charge cannot hide an unknown cost
# ----------------------------------------------------------------------------------------------


def _unknown_cost_setup(client: TestClient) -> int:
    csv_text = NPS_CSV_HEADER + _csv_row(
        scheme_code="SM001003",
        name="Unknown Cost Scheme",
        manager="SBI Pension Funds",
        asset_class="E",
        event_type="OPENING_LOT",
        day="2025-01-01",
        qty="10",
        price="0",
        amount="0",
        cost_known="false",
        acquired_known="false",
    ) + _csv_row(
        scheme_code="SM001003",
        name="Unknown Cost Scheme",
        manager="SBI Pension Funds",
        asset_class="E",
        event_type="BUY",
        day="2025-01-02",
        qty="100",
        price="30",
        amount="3000",
    )
    _csv_import(client, csv_text, "unknown.csv")
    return next(
        h["instrument_id"] for h in _holdings(client).values() if h["ticker"] == "SM001003"
    )


@pytest.mark.parametrize(
    ("charge", "units", "unknown_units"),
    [("9", "101.0000", "1.0000"), ("10", "100.0000", "100.0000")],
)
def test_charge_of_unknown_cost_units_keeps_remaining_cost_unknown(
    tmp_path: Path, charge: str, units: str, unknown_units: str
) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _unknown_cost_setup(client)
    _set_nav(client, inst, "25")
    r = client.post(
        "/api/nps/charges",
        json={"pan": PAN, "pran": PRAN, "instrument_id": inst, "trade_date": "2026-01-10", "quantity": charge},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    h = _holdings(client)[inst]
    assert h["units"] == units
    assert h["cost_basis"] is None
    assert h["cost_unknown_units"] == unknown_units
    assert h["unrealized_gain"] is None


def test_charge_across_known_and_unknown_lots_keeps_unknown_flag(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _unknown_cost_setup(client)
    _set_nav(client, inst, "25")
    r = client.post(
        "/api/nps/charges",
        json={"pan": PAN, "pran": PRAN, "instrument_id": inst, "trade_date": "2026-01-10", "quantity": "60"},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    h = _holdings(client)[inst]
    assert h["units"] == "50.0000"
    assert h["cost_basis"] is None
    assert h["cost_unknown_units"] == "50.0000"
    assert h["unrealized_gain"] is None


# ----------------------------------------------------------------------------------------------
# Point 5: leftovers removed
# ----------------------------------------------------------------------------------------------


def test_scheme_change_api_has_no_old_alias_and_no_to_event_ids(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _contribute(client, day="2025-01-01", qty="100", price="20")["instrument_id"]
    r = client.post(
        "/api/nps/scheme-changes",
        json={
            "pan": PAN,
            "pran": PRAN,
            "from_instrument_id": inst,
            "trade_date": "2026-01-10",
            "quantity": "10",
            "to_quantity": "12",
            "to_scheme_code": "SM001004",
            "to_pension_fund_manager": "SBI Pension Funds",
            "to_asset_class": "C",
            "to_tier": "I",
        },
        headers=ORIGIN,
    )
    assert r.status_code in (400, 422), r.text
    r = _change(client, from_instrument_id=inst, units_out="10", units_in="12")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "to_event_ids" not in body
    assert "to_event_id" in body


# ----------------------------------------------------------------------------------------------
# Whole random history: imports, edits, deletes, undo and archive roundtrip at every step
# ----------------------------------------------------------------------------------------------


def _independent_nps_db(cfg: Config) -> dict[int, list[dict[str, Any]]]:
    conn = connect_rw(cfg.db_path)
    try:
        raw_rows = conn.execute(
            """
            SELECT le.id, le.event_type, le.trade_date, le.quantity, le.amount, le.detail,
                   le.instrument_id
            FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
            WHERE i.kind = 'nps' AND le.event_type != 'REVERSAL'
              AND NOT EXISTS (
                SELECT 1 FROM ledger_events rev
                WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            ORDER BY le.id ASC
            """
        ).fetchall()
    finally:
        conn.close()
    events = []
    for r in raw_rows:
        events.append(
            {
                "id": int(r["id"]),
                "event_type": str(r["event_type"]),
                "day": date.fromisoformat(str(r["trade_date"])),
                "quantity": D(str(r["quantity"])),
                "amount": D(str(r["amount"])),
                "detail": json.loads(r["detail"] or "{}"),
                "instrument_id": int(r["instrument_id"]),
            }
        )
    lots: dict[int, list[dict[str, Any]]] = {e["instrument_id"]: [] for e in events}

    def add_lots(iid: int, new_lots: list[dict[str, Any]]) -> None:
        lots.setdefault(iid, []).extend(new_lots)
        lots[iid].sort(key=lambda lot: lot["queue_date"])

    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for ev in events:
        by_day[ev["day"]].append(ev)
    for day in sorted(by_day):
        day_events = sorted(by_day[day], key=lambda e: e["id"])
        done_changes: set[str] = set()
        for ev in day_events:
            detail = ev["detail"]
            if detail.get("nps_scheme_change"):
                cid = str(detail.get("change_id") or "")
                if cid in done_changes:
                    continue
                done_changes.add(cid)
                group = [e for e in events if str(e["detail"].get("change_id") or "") == cid]
                outs = [e for e in group if e["event_type"] == "TRANSFER_OUT"]
                ins = [e for e in group if e["event_type"] == "TRANSFER_IN"]
                if len(outs) != 1 or len(ins) != 1:
                    continue
                out_ev, in_ev = outs[0], ins[0]
                src, dst = out_ev["instrument_id"], in_ev["instrument_id"]
                out_u, in_u = out_ev["quantity"], in_ev["quantity"]
                src_lots = lots.setdefault(src, [])
                slices: list[dict[str, Any]] = []
                need = out_u
                while need > 0 and src_lots:
                    lot = src_lots[0]
                    take = min(need, lot["units"])
                    if take >= lot["units"]:
                        cost, known = lot["cost"], lot["known"]
                        src_lots.pop(0)
                    else:
                        frac = take / lot["units"]
                        cost = lot["cost"] * frac
                        known = lot["known"]
                        lot["units"] -= take
                        lot["cost"] -= cost
                    slices.append({"units": take, "cost": cost if known else D("0"), "known": known, "acq_date": lot["acq_date"]})
                    need -= take
                new_lots: list[dict[str, Any]] = []
                if not slices:
                    new_lots.append({"units": in_u, "cost": D("0"), "known": False, "acq_date": day, "queue_date": day})
                else:
                    consumed = sum((s["units"] for s in slices), D("0"))
                    has_rem = consumed < out_u
                    targets: list[D] = []
                    remaining = in_u
                    with localcontext() as ctx:
                        ctx.prec = 60
                        for idx, sl in enumerate(slices):
                            if has_rem or idx < len(slices) - 1:
                                target = (in_u * sl["units"] / out_u).quantize(D("0.00000001"))
                            else:
                                target = remaining
                            targets.append(target)
                            remaining -= target
                        if has_rem and remaining > 0:
                            targets.append(remaining)
                    for idx, sl in enumerate(slices):
                        target = targets[idx]
                        if target <= 0:
                            continue
                        new_lots.append({"units": target, "cost": sl["cost"], "known": sl["known"], "acq_date": sl["acq_date"], "queue_date": day})
                    if len(targets) > len(slices) and targets[len(slices)] > 0:
                        new_lots.append({"units": targets[len(slices)], "cost": D("0"), "known": False, "acq_date": day, "queue_date": day})
                add_lots(dst, new_lots)
            elif ev["event_type"] == "BUY":
                add_lots(ev["instrument_id"], [{"units": ev["quantity"], "cost": ev["amount"], "known": True, "acq_date": day, "queue_date": day}])
            elif detail.get("nps_charge"):
                source_lots = lots.setdefault(ev["instrument_id"], [])
                need = ev["quantity"]
                carry_cost = D("0")
                carry_unknown = False
                while need > 0 and source_lots:
                    lot = source_lots[0]
                    take = min(need, lot["units"])
                    if take >= lot["units"]:
                        carry_cost += lot["cost"]
                        carry_unknown = carry_unknown or not lot["known"]
                        source_lots.pop(0)
                    else:
                        lot["units"] -= take
                    need -= take
                if source_lots and (carry_cost != 0 or carry_unknown):
                    source_lots[0]["cost"] += carry_cost
                    if carry_unknown:
                        source_lots[0]["known"] = False
    return {iid: [lot for lot in ls if lot["units"] > 0] for iid, ls in lots.items()}


def _assert_whole_matches(client: TestClient, cfg: Config, log: list[str]) -> None:
    expected = _independent_nps_db(cfg)
    actual = _holdings(client)
    for iid, lots in expected.items():
        units = sum((D(lot["units"]) for lot in lots), D("0"))
        if units <= 0:
            continue
        assert iid in actual, (log, iid, expected, actual)
        h = actual[iid]
        assert D(h["units"]) == D(f"{units:.4f}"), (log, iid, h, units)
        known = all(lot["known"] for lot in lots)
        if known:
            cost = sum((D(lot["cost"]) for lot in lots), D("0"))
            assert h["cost_basis"] == f"{cost:.2f}", (log, iid, h, cost)
        else:
            assert h["cost_basis"] is None, (log, iid, h, lots)
            unknown = sum((D(lot["units"]) for lot in lots if not lot["known"]), D("0"))
            assert D(h["cost_unknown_units"]) == D(f"{unknown:.4f}"), (log, iid, h, unknown)
    actual_ids = {iid for iid, h in actual.items() if D(h["units"]) > 0}
    expected_ids = {
        iid for iid, lots in expected.items()
        if sum((D(lot["units"]) for lot in lots), D("0")) > 0
    }
    assert actual_ids == expected_ids, (log, actual, expected)


def test_whole_random_history_with_imports_undo_and_archive(tmp_path: Path) -> None:
    seeds = [int(s) for s in os.environ.get("NPS_REVIEW143C_SEEDS", "1,2").split(",") if s.strip()]
    for seed in seeds:
        rng = random.Random(seed)
        cfg = _cfg(tmp_path, f"whole{seed}")
        client = _client(cfg)
        schemes = {
            "SM001003": ("E", "SBI Pension Funds", "SBI NPS E"),
            "SM001004": ("C", "SBI Pension Funds", "SBI NPS C"),
            "SM001005": ("G", "HDFC Pension Funds", "HDFC NPS G"),
        }
        days = [date(2025, 1, 1) + timedelta(days=11 * i) for i in range(60)]
        rng.shuffle(days)
        scheme_ids: dict[str, int] = {}
        log: list[str] = []

        def next_day(_days=days) -> str:
            return _days.pop().isoformat()

        def import_csv(
            text: str,
            name: str,
            resolution: str | None = None,
            _client=client,
        ) -> int:
            res, _ = _csv_import(_client, text, name, resolution=resolution)
            return int(res["import_file_id"])

        # Initial manual contributions.
        day_e = next_day()
        inst_e = _contribute(client, day=day_e, qty="100", price="20", scheme_code="SM001003", asset_class="E", name="E", manager="SBI Pension Funds")["instrument_id"]
        scheme_ids["SM001003"] = inst_e
        day_c = next_day()
        inst_c = _contribute(client, day=day_c, qty="50", price="30", scheme_code="SM001004", asset_class="C", name="C", manager="SBI Pension Funds")["instrument_id"]
        scheme_ids["SM001004"] = inst_c
        log.append("initial")
        _assert_whole_matches(client, cfg, log)
        _archive_roundtrip(client, tmp_path, f"whole{seed}_0")

        # Import 1: replaces the manual contribution made by hand, plus another contribution.
        file1 = NPS_CSV_HEADER + _csv_row(
            scheme_code="SM001003", name="E", manager="SBI Pension Funds", asset_class="E",
            event_type="BUY", day=day_e, qty="100", price="40", amount="4000",
        ) + _csv_row(
            scheme_code="SM001004", name="C", manager="SBI Pension Funds", asset_class="C",
            event_type="BUY", day=next_day(), qty="20", price="25", amount="500",
        )
        imp1 = import_csv(file1, "file1.csv", resolution="replace_existing")
        log.append("import1")
        _assert_whole_matches(client, cfg, log)
        _archive_roundtrip(client, tmp_path, f"whole{seed}_1")

        # Import 2: a change file; later combined with a same-day chain/backdated manual change.
        file2 = NPS_CSV_HEADER + _csv_row(
            scheme_code="SM001004", name="C", manager="SBI Pension Funds", asset_class="C",
            event_type="TRANSFER_OUT", day="2025-06-01", qty="20", price="0", amount="0",
        ) + _csv_row(
            scheme_code="SM001005", name="G", manager="HDFC Pension Funds", asset_class="G",
            event_type="TRANSFER_IN", day="2025-06-01", qty="25", price="0", amount="0",
        )
        imp2 = import_csv(file2, "file2.csv")
        log.append("import2")
        _assert_whole_matches(client, cfg, log)
        _archive_roundtrip(client, tmp_path, f"whole{seed}_2")

        # Same-day chained manual changes and a backdated contribution.
        ch1 = _change(client, from_instrument_id=scheme_ids["SM001003"], to_scheme_code="SM001004", to_asset_class="C", to_manager="SBI Pension Funds", units_out="30", units_in="35", day="2025-07-01", confirm_shortfall=True)
        assert ch1.status_code == 200, (log, ch1.text)
        scheme_ids["SM001004"] = ch1.json()["to_instrument_id"]
        ch2 = _change(client, from_instrument_id=scheme_ids["SM001004"], to_scheme_code="SM001005", to_asset_class="G", to_manager="HDFC Pension Funds", units_out="10", units_in="12", day="2025-07-01", confirm_shortfall=True)
        assert ch2.status_code == 200, (log, ch2.text)
        scheme_ids["SM001005"] = ch2.json()["to_instrument_id"]
        log.append("same-day chain")
        _assert_whole_matches(client, cfg, log)
        _archive_roundtrip(client, tmp_path, f"whole{seed}_3")
        _contribute(client, day="2024-12-01", qty="15", price="10", scheme_code="SM001005", asset_class="G", name="G", manager="HDFC Pension Funds")
        log.append("backdated contribution")
        _assert_whole_matches(client, cfg, log)
        _archive_roundtrip(client, tmp_path, f"whole{seed}_4")

        active_imports = [imp1, imp2]
        operations = ["contribute", "change", "charge", "edit", "delete", "undo"]
        rng.shuffle(operations)
        for step, op in enumerate(operations):
            if op == "undo" and not active_imports:
                op = "contribute"
            if op == "contribute":
                code = rng.choice(list(schemes))
                asset, manager, name = schemes[code]
                _contribute(client, day=next_day(), qty=str(rng.randint(5, 40)), price=str(rng.randint(10, 30)), scheme_code=code, asset_class=asset, name=name, manager=manager)
            elif op == "change":
                src = rng.choice(list(schemes))
                if src not in scheme_ids:
                    code = next(iter(scheme_ids))
                else:
                    code = src
                dst = rng.choice([c for c in schemes if c != code])
                asset, manager, _ = schemes[dst]
                r = _change(client, from_instrument_id=scheme_ids[code], to_scheme_code=dst, to_asset_class=asset, to_manager=manager, units_out=str(rng.randint(1, 25)), units_in=str(rng.randint(1, 30)), day=next_day(), confirm_shortfall=True)
                assert r.status_code == 200, (log, r.text)
                scheme_ids[dst] = r.json()["to_instrument_id"]
            elif op == "charge":
                code = rng.choice(list(scheme_ids))
                r = client.post("/api/nps/charges", json={"pan": PAN, "pran": PRAN, "instrument_id": scheme_ids[code], "trade_date": next_day(), "quantity": str(rng.randint(1, 15)), "confirm_shortfall": True}, headers=ORIGIN)
                assert r.status_code == 200, (log, r.text)
            elif op == "edit":
                buys = [e for e in _events(client) if e.get("instrument_kind") == "nps" and e["event_type"] == "BUY"]
                if buys:
                    ev = rng.choice(buys)
                    qty = rng.randint(5, 40)
                    price = rng.randint(10, 30)
                    r = client.patch(f"/api/events/{ev['id']}", json={"quantity": str(qty), "price": str(price), "amount": str(qty * price), "confirm_shortfall": True}, headers=ORIGIN)
                    assert r.status_code == 200, (log, r.text)
            elif op == "delete":
                candidates = [e for e in _events(client) if e.get("instrument_kind") == "nps" and e["event_type"] in ("BUY", "TRANSFER_OUT", "TRANSFER_IN")]
                if candidates:
                    ev = rng.choice(candidates)
                    r = client.request("DELETE", f"/api/events/{ev['id']}", json={"confirm_shortfall": True}, headers=ORIGIN)
                    assert r.status_code == 200, (log, r.text)
            else:
                fid = rng.choice(active_imports)
                r = client.post(f"/api/imports/{fid}/reverse", json={}, headers=ORIGIN)
                assert r.status_code == 200, (log, r.text)
                active_imports.remove(fid)
                log.append(f"undo import {fid}")
            log.append(f"step {step} {op}")
            _assert_whole_matches(client, cfg, log)
            _archive_roundtrip(client, tmp_path, f"whole{seed}_step{step}")


# ----------------------------------------------------------------------------------------------
# With "Read this file again" from #144
# ----------------------------------------------------------------------------------------------


def test_reading_an_nps_file_again_keeps_the_scheme_change_and_never_shows_the_pran(
    tmp_path: Path,
) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    text = NPS_CSV_HEADER + _csv_row(
        scheme_code="SM001003", name="SBI NPS Scheme E Tier I", manager="SBI Pension Funds",
        asset_class="E", event_type="BUY", day="2025-08-11", qty="100", price="20", amount="2000",
    )
    res, preview = _csv_import(client, text, "nps.csv")
    (inst_e,) = _holdings(client)
    change = _change(client, from_instrument_id=inst_e, units_out="60", units_in="75", day="2025-09-01")
    assert change.status_code == 200, change.text
    before = {k: (h["units"], h["cost_basis"]) for k, h in _holdings(client).items()}
    assert sorted(before.values()) == [("40.0000", "800.00"), ("75.0000", "1200.00")]

    # The keys from the first answer are sent back, as the Inbox does after a choice.
    (card,) = preview["unconfirmed_accounts"]
    conn = connect_rw(cfg.db_path)
    (account,) = [int(r[0]) for r in conn.execute("SELECT id FROM accounts")]
    conn.close()
    again = client.post(
        f"/api/imports/{res['import_file_id']}/reread",
        data={
            "pan_confirmations": json.dumps({card["account_key"]: PAN}),
            "account_overrides": json.dumps({card["account_key"]: account}),
        },
        headers=ORIGIN,
    )
    assert again.status_code == 200, again.text
    body = again.json()
    assert PRAN not in again.text
    assert body["reread"]["nothing_changes"] is True
    assert body["reread"]["starting_pan_confirmations"] == {card["account_key"]: PAN}
    assert body["reread"]["starting_account_overrides"] == {card["account_key"]: account}
    done = client.post(
        "/api/imports/commit", json={"preview_token": body["preview_token"]}, headers=ORIGIN
    )
    assert done.status_code == 200, done.text
    assert {k: (h["units"], h["cost_basis"]) for k, h in _holdings(client).items()} == before
    _archive_roundtrip(client, tmp_path, "after_reread")


def test_missing_pan_message_masks_the_pran(tmp_path: Path) -> None:
    client = _client(_cfg(tmp_path))
    row = _csv_row(
        scheme_code="SM001003", name="SBI NPS Scheme E Tier I", manager="SBI Pension Funds",
        asset_class="E", event_type="BUY", day="2025-08-11", qty="100", price="20", amount="2000",
    ).replace(PAN, "")
    r = client.post(
        "/api/imports/preview",
        files={"file": ("nps.csv", (NPS_CSV_HEADER + row).encode(), "text/csv")},
        headers=ORIGIN,
    )
    if r.status_code == 200:
        r = client.post(
            "/api/imports/commit", json={"preview_token": r.json()["preview_token"]}, headers=ORIGIN
        )
    assert r.status_code == 400, r.text
    assert PRAN not in r.text


@pytest.mark.parametrize(
    ("answer", "units"),
    [
        ("replace_existing", ["150.0000", "62.0000"]),
        ("keep_both", ["90.0000", "137.0000"]),
        ("skip", ["140.0000", "75.0000"]),
    ],
)
def test_conflict_answer_on_a_scheme_change_is_kept_when_the_file_is_read_again(
    tmp_path: Path, answer: str, units: list[str]
) -> None:
    """A CSV change without a change_id gets a new one on every read: it is still the same row."""
    client = _client(_cfg(tmp_path))
    inst_e = _contribute(client, day="2025-01-11", qty="200", price="20")["instrument_id"]
    change = _change(client, from_instrument_id=inst_e, units_out="60", units_in="75", day="2025-09-01",
                     to_scheme_code="SM001004")
    assert change.status_code == 200, change.text
    rows = [
        _csv_row(scheme_code=code, name=f"SBI NPS Scheme {asset} Tier I", manager="SBI Pension Funds",
                 asset_class=asset, event_type=kind, day="2025-09-01", qty=qty, price="0", amount="0")
        for code, asset, kind, qty in (
            ("SM001003", "E", "TRANSFER_OUT", "50"), ("SM001004", "C", "TRANSFER_IN", "62")
        )
    ]
    text = NPS_CSV_HEADER + "".join(rows)
    res, preview = _csv_import(client, text, "change.csv", resolution=answer)
    assert [d["status"] for d in preview["diff_events"]] == ["conflict", "conflict"]
    assert [h["units"] for _i, h in sorted(_holdings(client).items())] == units

    body = client.post(f"/api/imports/{res['import_file_id']}/reread", headers=ORIGIN).json()
    assert set(body["reread"]["starting_conflict_resolutions"].values()) == {answer}
    assert body["reread"]["nothing_changes"] is True
    assert body["reread"]["holding_changes"] == []
    done = client.post(
        "/api/imports/commit", json={"preview_token": body["preview_token"]}, headers=ORIGIN
    )
    assert done.status_code == 200, done.text
    assert [h["units"] for _i, h in sorted(_holdings(client).items())] == units

    if answer == "skip":
        other = text + _csv_row(
            scheme_code="SM001003", name="SBI NPS Scheme E Tier I", manager="SBI Pension Funds",
            asset_class="E", event_type="BUY", day="2025-10-01", qty="1", price="20", amount="20",
        )
        again = client.post(
            "/api/imports/preview", files={"file": ("other.csv", other.encode(), "text/csv")},
            headers=ORIGIN,
        ).json()
        assert again["skipped_before_count"] == 2


@pytest.mark.parametrize("second_source", ["G", "E"])
def test_reading_again_shows_holdings_whose_change_is_paired_differently(
    tmp_path: Path, second_source: str
) -> None:
    """Equal units but another partner moves cost and dates, so it isn't "nothing changes".

    With E as both sources the two rows out are equal, yet the first uses up the older purchase.
    """
    client = _client(_cfg(tmp_path))
    source_code = {"E": "SM001003", "G": "SM001005"}[second_source]
    _contribute(client, day="2025-01-11", qty="400", price="20")
    _contribute(client, day="2024-01-11", qty="50", price="5", scheme_code=source_code,
                asset_class=second_source, name=f"SBI NPS Scheme {second_source} Tier I")

    def text(id_of_c: str, id_of_a: str) -> str:
        rows = [
            _csv_row(scheme_code=code, name=f"SBI NPS Scheme {asset} Tier I", manager="SBI Pension Funds",
                     asset_class=asset, event_type=kind, day="2025-09-01", qty=qty, price="0",
                     amount="0").rstrip("\n") + f",{change}\n"
            for code, asset, kind, qty, change in (
                ("SM001003", "E", "TRANSFER_OUT", "50", "one"),
                ("SM001004", "C", "TRANSFER_IN", "40", id_of_c),
                (source_code, second_source, "TRANSFER_OUT", "50", "two"),
                ("SM001006", "A", "TRANSFER_IN", "40", id_of_a),
            )
        ]
        return NPS_CSV_HEADER.rstrip("\n") + ",change_id\n" + "".join(rows)

    def costs() -> dict[str, str]:
        return {h["name"]: h["cost_basis"] for h in _holdings(client).values()}

    first, _ = _csv_import(client, text("one", "two"), "first.csv")
    # The same pairing again: nothing changes.
    unchanged = client.post(f"/api/imports/{first['import_file_id']}/reread", headers=ORIGIN).json()
    assert unchanged["reread"]["nothing_changes"] is True
    before = costs()
    _csv_import(client, text("two", "one"), "swapped.csv")
    assert costs() == before

    body = client.post(f"/api/imports/{first['import_file_id']}/reread", headers=ORIGIN).json()
    assert body["reread"]["nothing_changes"] is False
    done = client.post(
        "/api/imports/commit", json={"preview_token": body["preview_token"]}, headers=ORIGIN
    )
    assert done.status_code == 200, done.text
    after = costs()
    moved = {name for name in after if after[name] != before[name]}
    assert moved == {"SBI NPS Scheme C Tier I", "SBI NPS Scheme A Tier I"}
    assert moved <= {h["name"] for h in body["reread"]["holding_changes"]}


def test_same_day_nps_scheme_change_with_left_out_leg_keeps_twr_accurate() -> None:
    """Same-day NPS switches across the TWR boundary must not invent gains or losses (#372)."""
    from chavanni.core.ledger.models import (
        Account,
        Instrument,
        Ledger,
        LedgerEvent,
        PanInfo,
        PricePoint,
    )

    def make_ledger(
        events: list[LedgerEvent],
        prices: dict[int, list[PricePoint]],
        *,
        as_of: date = date(2025, 2, 10),
    ) -> Ledger:
        accounts = {
            1: Account(1, "nps", "NPS Tier I", "110000000041", PAN, "single", None, "active", None),
        }
        instruments = {
            iid: Instrument(
                iid, "nps", None, None, f"SM00000{iid}", None, f"Scheme {iid}", "Test Manager",
                "NPS", "Tier I", None, None, None, None, None, "INR",
                {"scheme_code": f"SM00000{iid}", "pension_fund_manager": "Test Manager", "asset_class": "E", "tier": "I"},
            )
            for iid in (1, 2, 3, 4)
        }
        return Ledger(
            as_of=as_of,
            pans={PAN: PanInfo(PAN, "Test", True, "p1")},
            accounts=accounts,
            instruments=instruments,
            events=events,
            corporate_actions={},
            prices_by_inst=prices,
            scheme_classes={},
            nav_2018={},
            snapshots=[],
            mf_holdings={},
            import_latest_dates={},
        )

    def ev(
        eid: int,
        etype: str,
        iid: int,
        day: date,
        qty: str,
        amount: str = "0",
        detail: dict | None = None,
    ) -> LedgerEvent:
        q = D(qty)
        a = D(amount)
        return LedgerEvent(
            id=eid, event_type=etype, account_id=1, instrument_id=iid, trade_date=day,
            settle_date=None, quantity=q, price=(a / q if q and a else D("0")),
            amount=a, fees=D("0"), currency="INR", related_event_id=None,
            source_kind="manual", import_file_id=None, dedup_key=f"twr372-{eid}",
            occurrence_index=0, detail=detail or {},
        )

    def px(iid: int, day: date, price: str) -> PricePoint:
        return PricePoint(
            instrument_id=iid, as_of=day, price=D(price), prev_close=None,
            currency="INR", source="test",
        )

    flat_prices = {
        1: [px(1, date(2025, 1, 1), "10"), px(1, date(2025, 1, 31), "10"), px(1, date(2025, 2, 1), "10"), px(1, date(2025, 2, 10), "10")],
        2: [px(2, date(2025, 1, 1), "10"), px(2, date(2025, 1, 31), "10"), px(2, date(2025, 2, 1), "10"), px(2, date(2025, 2, 10), "10")],
        3: [px(3, date(2025, 2, 1), "10"), px(3, date(2025, 2, 10), "10")],
        4: [px(4, date(2025, 1, 1), "10"), px(4, date(2025, 1, 31), "10"), px(4, date(2025, 2, 1), "10"), px(4, date(2025, 2, 10), "10")],
    }
    start, end = date(2025, 1, 1), date(2025, 2, 10)

    # 1. Single-debit same-day switch with source left out (unmatched_disposal).
    l_src_out = make_ledger(
        [
            ev(1, "BUY", 1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
            ev(2, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c1", "to_instrument_id": 3}),
            ev(3, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c1", "from_instrument_id": 2}),
        ],
        flat_prices,
    )
    assert returns_left_out(l_src_out).twr_ids == frozenset({2})
    assert twr_and_series(l_src_out, start, end).twr_pct == D("0.0")

    # 2. Mirror: destination left out (price_missing), counted source switched out on same day.
    l_dst_out = make_ledger(
        [
            ev(1, "BUY", 1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
            ev(2, "BUY", 2, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
            ev(3, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c2", "to_instrument_id": 3}),
            ev(4, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c2", "from_instrument_id": 2}),
        ],
        {k: v for k, v in flat_prices.items() if k != 3},
    )
    assert returns_left_out(l_dst_out).twr_ids == frozenset({3})
    assert twr_and_series(l_dst_out, start, end).twr_pct == D("0.0")

    # 2b. Mirror when fully disposed source has no stored NAV or trade price (with or without change_amount).
    for extra_detail in ({"change_amount": "1000"}, {}):
        l_dst_out_no_nav = make_ledger(
            [
                ev(1, "BUY", 1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
                LedgerEvent(
                    id=2, event_type="BUY", account_id=1, instrument_id=2, trade_date=date(2025, 1, 1),
                    settle_date=None, quantity=D("100"), price=D("0"), amount=D("1000"), fees=D("0"),
                    currency="INR", related_event_id=None, source_kind="manual", import_file_id=None,
                    dedup_key="twr372-no-nav", occurrence_index=0, detail={"nps_contribution": True},
                ),
                ev(3, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c2b", "to_instrument_id": 3, **extra_detail}),
                ev(4, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c2b", "from_instrument_id": 2, **extra_detail}),
            ],
            {1: flat_prices[1]},
        )
        assert twr_and_series(l_dst_out_no_nav, start, end).twr_pct == D("0.0")

    # 3. Multi-debit same-day switch: Scheme 4 (counted, 400) + Scheme 2 (left out, 600) -> Scheme 3 (1000).
    multi_events = [
        ev(1, "BUY", 1, date(2025, 1, 1), "60", "600", {"nps_contribution": True}),
        ev(2, "BUY", 4, date(2025, 1, 1), "40", "400", {"nps_contribution": True}),
        ev(3, "TRANSFER_OUT", 4, date(2025, 2, 1), "40", "0", {"nps_scheme_change": True, "change_id": "c3", "change_amount": "400", "to_instrument_id": 3}),
        ev(4, "TRANSFER_OUT", 2, date(2025, 2, 1), "60", "0", {"nps_scheme_change": True, "change_id": "c3", "change_amount": "600", "to_instrument_id": 3}),
        ev(5, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c3", "change_amount": "1000"}),
    ]
    assert twr_and_series(make_ledger(multi_events, flat_prices), start, end).twr_pct == D("0.0")
    # Netting per (group, day) avoids diluting a +₹100 gain on switch day (1700 / (1000 + 600) = 6.25% -> 6.3%).
    rising_prices = {
        1: [px(1, date(2025, 1, 1), "10"), px(1, date(2025, 1, 31), "10"), px(1, date(2025, 2, 1), "11.6666666667"), px(1, date(2025, 2, 10), "11.6666666667")],
        2: flat_prices[2],
        3: flat_prices[3],
        4: flat_prices[4],
    }
    assert twr_and_series(make_ledger(multi_events, rising_prices), start, end).twr_pct == D("6.3")

    # 4. Fully counted same-day switch stays flow-free so a small NAV spread is preserved.
    spread_prices = {
        2: [px(2, date(2025, 1, 1), "10"), px(2, date(2025, 1, 31), "10"), px(2, date(2025, 2, 1), "10")],
        3: [px(3, date(2025, 2, 1), "10.01"), px(3, date(2025, 2, 10), "10.01")],
    }
    l_spread = make_ledger(
        [
            ev(1, "BUY", 2, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
            ev(2, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c4", "to_instrument_id": 3}),
            ev(3, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c4", "from_instrument_id": 2}),
        ],
        spread_prices,
    )
    assert twr_and_series(l_spread, start, end).twr_pct == D("0.1")

    # 5. Counted destination is the only counted holding: effective start is the switch date, not the left-out source's earlier buy.
    l_only_dest = make_ledger(
        [
            ev(1, "BUY", 2, date(2024, 1, 1), "50", "500", {"nps_contribution": True}),
            ev(2, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c5", "to_instrument_id": 3}),
            ev(3, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "change_id": "c5", "from_instrument_id": 2}),
        ],
        {
            2: [px(2, date(2024, 1, 1), "10"), px(2, date(2025, 2, 1), "10")],
            3: [px(3, date(2025, 2, 1), "10"), px(3, date(2025, 2, 10), "11")],
        },
    )
    only_dest_series = twr_and_series(l_only_dest, date(2024, 1, 1), end)
    assert only_dest_series.annualised is False
    assert only_dest_series.twr_pct == D("10.0")
    assert only_dest_series.points[0].as_of == date(2025, 2, 1)

    # 6. Legacy 1-to-1 same-day switch without change_id:
    #    - with a left-out source, keeps flat TWR at 0.0%;
    #    - when both legs are counted, stays flow-free and preserves a small NAV spread.
    l_legacy = make_ledger(
        [
            ev(1, "BUY", 1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
            ev(2, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "to_instrument_id": 3}),
            ev(3, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "from_instrument_id": 2}),
        ],
        flat_prices,
    )
    assert twr_and_series(l_legacy, start, end).twr_pct == D("0.0")
    l_legacy_spread = make_ledger(
        [
            ev(1, "BUY", 2, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
            ev(2, "TRANSFER_OUT", 2, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "to_instrument_id": 3}),
            ev(3, "TRANSFER_IN", 3, date(2025, 2, 1), "100", "0", {"nps_scheme_change": True, "from_instrument_id": 2}),
        ],
        spread_prices,
    )
    assert twr_and_series(l_legacy_spread, start, end).twr_pct == D("0.1")
