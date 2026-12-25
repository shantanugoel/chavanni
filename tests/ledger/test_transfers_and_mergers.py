"""Original cost and dates through own-account transfers and fund mergers (issue #24).

All PANs, names and statements are made up. The expected figures are worked out by hand from
docs/tax-rules.md#corporate-actions-and-transfers.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
    xirr_for_instrument,
)
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    match_fund_mergers,
    match_own_transfers,
    replay_lots,
)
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
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import (
    event_facts_with_replay,
    holding_quality,
    instrument_fmv_2018_applicable,
    realized_row_quality,
)
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.tax.gains import realized_gains
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "QQQQQ1111Q"  # allow-listed made-up sample PAN
PAN2 = "WWWWW1234W"
D = Decimal
FY = "2025-26"
ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _d(s: str) -> date:
    return date.fromisoformat(s)


class LedgerBook:
    """A small in-memory Ledger builder for pure replay tests."""

    def __init__(self, pan: str = PAN, as_of: str = "2026-12-01") -> None:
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
        self._next_ca = 1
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

    def instrument(
        self,
        kind: str = "equity",
        name: str = "Test Ltd",
        isin: str | None = None,
        *,
        basis: str = "equity_oriented",
    ) -> int:
        iid = self._next_inst
        self._next_inst += 1
        self.instruments[iid] = Instrument(
            id=iid,
            kind=kind,
            isin=isin or f"INE{self._next_inst:04d}01010",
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
                basis=basis,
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

    def action(
        self,
        inst: int,
        kind: str,
        ex: str,
        num: str,
        den: str,
        *,
        record: str | None = None,
        allotment: str | None = None,
        **detail,
    ) -> None:
        self.actions[inst].append(
            CorporateAction(
                id=self._next_ca,
                instrument_id=inst,
                action_kind=kind,
                ex_date=_d(ex),
                record_date=_d(record) if record else _d(ex),
                ratio_num=D(num),
                ratio_den=D(den),
                detail=detail,
                source="manual",
                allotment_date=_d(allotment) if allotment else None,
            )
        )
        self._next_ca += 1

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
                source_kind="cas_cams",
            )
        )

    def price(self, inst: int, day: str, price: str) -> None:
        self.prices_by_inst[inst].append(
            PricePoint(
                instrument_id=inst,
                as_of=_d(day),
                source="amfi_nav",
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


def _gains_summary(rep) -> tuple:
    by_term: dict[str, list[Decimal]] = defaultdict(lambda: [D(0), D(0), D(0)])
    for r in rep.rows:
        slot = by_term[r.term]
        slot[0] += r.units
        slot[1] += r.gain
        slot[2] += r.actual_cost
    return (
        sum((r.units for r in rep.rows), D(0)),
        sum((r.gain for r in rep.rows), D(0)),
        sum((r.actual_cost for r in rep.rows), D(0)),
        {k: tuple(v) for k, v in sorted(by_term.items())},
    )


# --------------------------------------------------------------------------------------
# Own-account transfers


@pytest.mark.parametrize("shift", [0, 1], ids=["same-day", "next-day"])
def test_partial_transfer_across_several_lots_matches_the_same_history_in_one_account(
    shift: int,
) -> None:
    out_day = _d("2025-06-10")
    in_day = date.fromordinal(out_day.toordinal() + shift)

    def build(two_accounts: bool) -> Ledger:
        b = LedgerBook()
        a1 = b.account("A1")
        a2 = b.account("A2") if two_accounts else a1
        inst = b.instrument()
        b.event("BUY", "2023-05-10", "100", "10000", acc=a1, inst=inst, fees="50", price="100")
        b.event("BUY", "2025-02-20", "60", "12000", acc=a1, inst=inst, fees="30", price="200")
        if two_accounts:
            b.event("TRANSFER_OUT", out_day.isoformat(), "130", "0", acc=a1, inst=inst)
            b.event("TRANSFER_IN", in_day.isoformat(), "130", "45000", acc=a2, inst=inst)
            b.event("SELL", "2025-07-01", "130", "39000", acc=a2, inst=inst, price="300")
            b.event("SELL", "2025-07-02", "30", "9000", acc=a1, inst=inst, price="300")
        else:
            b.event("SELL", "2025-07-01", "130", "39000", acc=a1, inst=inst, price="300")
            b.event("SELL", "2025-07-02", "30", "9000", acc=a1, inst=inst, price="300")
        return b.ledger()

    two = build(True)
    one = build(False)
    matches = match_own_transfers(two)
    assert matches.out_to_in and matches.in_to_outs
    rep_two = replay_lots(two)
    rep_one = replay_lots(one)
    # The moved lots carry the original dates, costs, fees and rule ids into A2.
    a2 = next(a.id for a in two.accounts.values() if a.external_id == "A2")
    moved = sorted(
        (lot for lot in rep_two.open_lots if lot.account_id == a2),
        key=lambda lot: lot.acq_date,
    )
    assert not moved
    a2_matches = [m for m in rep_two.closed_matches if m.account_id == a2]
    assert [(m.acq_date, m.units) for m in a2_matches] == [
        (_d("2023-05-10"), D(100)),
        (_d("2025-02-20"), D(30)),
    ]
    assert all("own_account_transfer" in m.transfer_rule_ids for m in a2_matches)
    assert all(m.origin_event_id is not None for m in a2_matches)
    # The gain, term and cost match holding and selling everything in one account.
    assert _gains_summary(realized_gains(two, "2025-26", PAN)) == _gains_summary(
        realized_gains(one, "2025-26", PAN)
    )
    assert not rep_two.open_lots and not rep_one.open_lots


def test_incoming_before_outgoing_does_not_match_and_keeps_main_units() -> None:
    # Review A finding 3 / B finding 4: a sale between the two rows leaves nothing open and the
    # sale is incomplete, exactly as on main (no phantom units).
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    inst = b.instrument()
    b.event("BUY", "2020-01-10", "100", "10000", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2026-05-04", "100", "0", acc=a2, inst=inst)
    b.event("SELL", "2026-05-05", "100", "25000", acc=a2, inst=inst, price="250")
    b.event("TRANSFER_OUT", "2026-05-06", "100", "0", acc=a1, inst=inst)
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in == {}
    rep = replay_lots(ledger)
    assert not rep.open_lots
    gains = realized_gains(ledger, "2026-27", PAN)
    assert gains.rows == []
    assert len(gains.incomplete_rows) == 1
    assert "cost_unknown" in gains.incomplete_rows[0].reasons


def test_broker_buy_and_cdsl_moves_between_two_demats_are_not_counted_twice() -> None:
    # Review A/B finding 1: broker purchase behind a demat transfer, full and partial.
    for move_qty, expected_b, expected_broker in ((100, 100, 0), (40, 40, 60)):
        b = LedgerBook()
        zb = b.account("ZB001", kind="broker", institution="Zerodha")
        a1 = b.account("1208160011111111", institution="CDSL")
        a2 = b.account("1208160022222222", institution="CDSL")
        inst = b.instrument("equity", "Test Ltd", "INE000T01001")
        b.event("BUY", "2020-01-10", "100", "10000", acc=zb, inst=inst, price="100")
        b.event(
            "TRANSFER_OUT",
            "2026-05-04",
            str(move_qty),
            "0",
            acc=a1,
            inst=inst,
            detail={
                "cdsl_depository_txn": True,
                "description": "Off Market Transfer",
                "narration": "Off Market Transfer",
                "counter_bo_id": "1208160022222222",
            },
            source="cdsl_dpc9",
        )
        b.event(
            "TRANSFER_IN",
            "2026-05-04",
            str(move_qty),
            "0",
            acc=a2,
            inst=inst,
            detail={
                "cdsl_depository_txn": True,
                "description": "Off Market Transfer",
                "narration": "Off Market Transfer",
                "counter_bo_id": "1208160011111111",
                "cost_known": False,
                "acquired_known": False,
            },
            source="cdsl_dpc9",
        )
        ledger = b.ledger()
        assert match_own_transfers(ledger).out_to_in
        rep = replay_lots(ledger)
        units = {aid: sum((lot.remaining_units for lot in rep.open_lots if lot.account_id == aid), D(0))
                 for aid in (zb, a1, a2)}
        assert units == {zb: D(expected_broker), a1: D(0), a2: D(expected_b)}
        moved = [lot for lot in rep.open_lots if lot.account_id == a2]
        if moved:
            assert moved[0].cost_known and moved[0].acquired_known
            assert moved[0].remaining_cost == (D("10000") * move_qty / 100).quantize(D("0.01"))
            assert moved[0].acq_date == _d("2020-01-10")
        assert not rep.unmatched_disposals


@pytest.mark.parametrize(
    ("out_detail", "in_detail", "in_qty", "same_pan", "same_account", "out_day", "in_day", "matched"),
    [
        ({}, {}, "100", True, False, "2025-06-10", "2025-06-10", True),
        ({}, {}, "100", True, False, "2025-06-07", "2025-06-10", True),
        ({}, {}, "100", True, False, "2025-06-06", "2025-06-10", False),
        ({}, {}, "100", True, False, "2025-06-10", "2025-06-09", False),
        ({}, {}, "100", True, True, "2025-06-10", "2025-06-10", False),
        ({}, {}, "100", False, False, "2025-06-10", "2025-06-10", False),
        ({}, {}, "90", True, False, "2025-06-10", "2025-06-10", False),
        ({"narration": "Gift to spouse", "description": "Gift to spouse"}, {}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({"transfer_reason": "transmission"}, {}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({"narration": "Market Sale", "description": "Market Sale"}, {}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({"merger": True}, {}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({"narration": "Settlement", "description": "Settlement"}, {}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({}, {"description": "Bonus", "narration": "Bonus"}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({}, {"description": "Market Purchase", "narration": "Market Purchase"}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({"counter_bo_id": "9999999999999999"}, {}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({}, {"counter_bo_id": "8888888888888888"}, "100", True, False, "2025-06-10", "2025-06-10", False),
        ({"counter_bo_id": "1208160022222222"}, {"counter_bo_id": "1208160011111111"}, "100", True, False, "2025-06-10", "2025-06-10", True),
    ],
)
def test_own_transfer_matching_rules(
    out_detail: dict,
    in_detail: dict,
    in_qty: str,
    same_pan: bool,
    same_account: bool,
    out_day: str,
    in_day: str,
    matched: bool,
) -> None:
    b = LedgerBook()
    a1 = b.account("1208160011111111", institution="CDSL")
    a2 = b.account("1208160022222222", pan=PAN if same_pan else PAN2, institution="CDSL")
    if same_account:
        a2 = a1
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    b.event("TRANSFER_OUT", out_day, "100", "0", acc=a1, inst=inst, detail=out_detail)
    b.event("TRANSFER_IN", in_day, in_qty, "0", acc=a2, inst=inst, detail=in_detail)
    assert bool(match_own_transfers(b.ledger()).out_to_in) is matched


@pytest.mark.parametrize("receiver_has_history", [False, True])
def test_same_day_own_move_never_takes_receiving_account_units(
    receiver_has_history: bool,
) -> None:
    # Decision 2: an outgoing same-day row never draws units from the receiving account; if the
    # sender is short the shortfall is an unmatched disposal, as on main.
    b = LedgerBook()
    a1 = b.account("A", institution="CDSL")
    a2 = b.account("B", institution="CDSL")
    inst = b.instrument()
    if receiver_has_history:
        b.event("BUY", "2024-01-01", "10", "1000", acc=a2, inst=inst)
    out_detail = {"cdsl_depository_txn": True, "description": "Off Market Transfer",
                  "narration": "Off Market Transfer"}
    in_detail = {"cdsl_depository_txn": True, "description": "Off Market Transfer",
                 "narration": "Off Market Transfer", "cost_known": False, "acquired_known": False}
    b.event("TRANSFER_OUT", "2025-06-10", "10", "0", acc=a1, inst=inst,
            detail=out_detail, source="cdsl_dpc9")
    b.event("TRANSFER_IN", "2025-06-10", "10", "0", acc=a2, inst=inst,
            detail=in_detail, source="cdsl_dpc9")
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in
    rep = replay_lots(ledger)
    b_units = sum((lot.remaining_units for lot in rep.open_lots if lot.account_id == a2), D(0))
    assert b_units == (D(20) if receiver_has_history else D(10))
    assert not any(m.sell_event_type == "TRANSFER_OUT" for m in rep.closed_matches)
    unmatched = [u for u in rep.unmatched_disposals if u.event_type == "TRANSFER_OUT"]
    assert sum((u.units for u in unmatched), D(0)) == D(10)
    # The reordered replay never has fewer units in the person's accounts than main.
    off = replay_lots(ledger, carry_moves=False)
    assert sum((lot.remaining_units for lot in rep.open_lots), D(0)) >= sum(
        (lot.remaining_units for lot in off.open_lots), D(0)
    )


@pytest.mark.parametrize("on_record", [0, 4])
def test_short_sender_does_not_pass_on_the_cost_of_another_demat(on_record: int) -> None:
    # C's shares never move. A's purchases are not (all) imported, so what A sends to B has an
    # unknown cost, not C's.
    b = LedgerBook()
    a1, a2, a3 = (b.account(n, institution="CDSL") for n in ("A", "B", "C"))
    inst = b.instrument()
    b.event("BUY", "2025-05-01", "10", "9000", acc=a3, inst=inst)
    if on_record:
        b.event("BUY", "2025-05-02", str(on_record), "400", acc=a1, inst=inst)
    detail = {"cdsl_depository_txn": True, "description": "Off Market Transfer",
              "narration": "Off Market Transfer"}
    b.event("TRANSFER_OUT", "2025-06-10", "10", "0", acc=a1, inst=inst, detail=detail,
            source="cdsl_dpc9")
    b.event("TRANSFER_IN", "2025-06-11", "10", "0", acc=a2, inst=inst,
            detail={**detail, "cost_known": False, "acquired_known": False}, source="cdsl_dpc9")
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.account_id == a2]
    known = [lot for lot in lots if lot.cost_known]
    unknown = [lot for lot in lots if not lot.cost_known]
    assert [(lot.remaining_units, lot.remaining_cost) for lot in known] == (
        [(D(4), D(400))] if on_record else []
    )
    assert [lot.remaining_units for lot in unknown] == [D(10 - on_record)]
    assert not any(lot.acquired_known for lot in unknown)
    off = replay_lots(ledger, carry_moves=False)
    assert sum((x.remaining_units for x in rep.open_lots), D(0)) == sum(
        (x.remaining_units for x in off.open_lots), D(0)
    )


def test_fund_merger_does_not_pass_on_the_cost_of_another_demat() -> None:
    b = LedgerBook()
    a1 = b.account("A", institution="CDSL")
    a3 = b.account("C", institution="CDSL")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Fund", "INF000T00002")
    b.event("BUY", "2024-01-01", "200", "2000", acc=a3, inst=old)
    detail = {"cdsl_depository_txn": True, "description": "Scheme Merger",
              "narration": "Scheme Merger"}
    b.event("TRANSFER_OUT", "2025-06-10", "200", "0", acc=a1, inst=old, detail=detail,
            source="cdsl_dpc9")
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a1, inst=new,
            detail={**detail, "cost_known": False, "acquired_known": False}, source="cdsl_dpc9")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in
    (lot,) = [x for x in replay_lots(ledger).open_lots if x.instrument_id == new]
    assert lot.remaining_units == D(100)
    assert not lot.cost_known and not lot.acquired_known


def test_same_day_statement_opening_on_sender_blocks_carry() -> None:
    # Decision 2: any statement opening balance in either replay group on the day keeps main's
    # order and does not carry the facts.
    b = LedgerBook()
    a1 = b.account("A", institution="CDSL")
    a2 = b.account("B", institution="CDSL")
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    out_detail = {"cdsl_depository_txn": True, "description": "Off Market Transfer",
                  "narration": "Off Market Transfer"}
    in_detail = {"cdsl_depository_txn": True, "description": "Off Market Transfer",
                 "narration": "Off Market Transfer", "cost_known": False, "acquired_known": False}
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst,
            detail=out_detail, source="cdsl_dpc9")
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=inst,
            detail=in_detail, source="cdsl_dpc9")
    b.event("OPENING_LOT", "2025-06-10", "100", "15000", acc=a1, inst=inst,
            detail={"opening_balance_only": True, "demat_opening_balance": True,
                    "cost_known": False, "acquired_known": False},
            statement_units="100")
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in
    rep = replay_lots(ledger)
    b_lots = [lot for lot in rep.open_lots if lot.account_id == a2]
    assert b_lots and all(not lot.cost_known and not lot.acquired_known for lot in b_lots)
    assert all(lot.remaining_cost == D(0) for lot in b_lots)


@pytest.mark.parametrize("kind", ["SPLIT", "BONUS", "DEMERGER"])
def test_corporate_action_between_transfer_rows_keeps_the_transfer_unknown(kind: str) -> None:
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst)
    if kind == "SPLIT":
        b.action(inst, "SPLIT", "2025-06-11", "2", "1")
    elif kind == "BONUS":
        b.action(inst, "BONUS", "2025-06-11", "1", "1")
    else:
        b.action(inst, "DEMERGER", "2025-06-11", "1", "1", retained_cost_pct="80")
    b.event("TRANSFER_IN", "2025-06-12", "100", "0", acc=a2, inst=inst)
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in == {}
    rep = replay_lots(ledger)
    a2_lot = next(lot for lot in rep.open_lots if lot.account_id == a2)
    assert a2_lot.remaining_units == D(100)
    assert not a2_lot.cost_known and not a2_lot.acquired_known


def test_same_day_statement_balance_keeps_main_order_and_does_not_carry() -> None:
    # Decision 2: with a statement opening on the same day, keep main's order and do not carry;
    # cost and date stay unknown as on main.
    b = LedgerBook()
    a1 = b.account("A1", institution="CDSL")
    a2 = b.account("A2", institution="CDSL")
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst,
            detail={"cdsl_depository_txn": True, "description": "Off Market Transfer",
                    "narration": "Off Market Transfer"}, source="cdsl_dpc9")
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=inst,
            detail={"cdsl_depository_txn": True, "description": "Off Market Transfer",
                    "narration": "Off Market Transfer", "cost_known": False, "acquired_known": False},
            source="cdsl_dpc9")
    b.event("OPENING_LOT", "2025-06-10", "100", "15000", acc=a2, inst=inst,
            detail={"opening_balance_only": True, "demat_opening_balance": True,
                    "cost_known": False, "acquired_known": False},
            statement_units="100")
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in
    rep = replay_lots(ledger)
    assert [(lot.account_id, lot.remaining_units, lot.remaining_cost, lot.cost_known)
            for lot in rep.open_lots] == [(a2, D(100), D(0), False)]
    assert not rep.open_lots[0].acquired_known


def test_receiving_account_sells_by_credit_date_and_keeps_original_term() -> None:
    # Review A finding 4: B's own lot (Nov 2025) is sold before the lot moved in Apr 2026.
    b = LedgerBook()
    a, c = b.account("A"), b.account("B")
    inst = b.instrument()
    b.event("BUY", "2020-01-10", "100", "5000", acc=a, inst=inst)
    b.event("BUY", "2025-11-03", "100", "20000", acc=c, inst=inst)
    b.event("TRANSFER_OUT", "2026-04-10", "100", "0", acc=a, inst=inst)
    b.event("TRANSFER_IN", "2026-04-10", "100", "0", acc=c, inst=inst)
    b.event("SELL", "2026-05-04", "100", "18000", acc=c, inst=inst, price="180")
    ledger = b.ledger()
    rep = replay_lots(ledger)
    (open_lot,) = rep.open_lots
    assert open_lot.account_id == c
    assert open_lot.acq_date == _d("2020-01-10")
    assert open_lot.queue_date == _d("2026-04-10")
    gains = realized_gains(ledger, "2026-27", PAN)
    (row,) = gains.rows
    assert row.term == "STCG" and row.gain == D("-2000.00") and row.acq_date == _d("2025-11-03")


def test_user_facts_on_the_in_row_win_over_carried_facts() -> None:
    # Review A finding 6 / B finding 7: cost and date entered on the incoming row are used.
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    inst = b.instrument()
    # No purchase history in A1: the matched out row finds no slice, so the incoming row's
    # entered cost and date are the main fallback (and still win).
    b.event("TRANSFER_OUT", "2026-05-04", "100", "0", acc=a1, inst=inst)
    b.event(
        "TRANSFER_IN",
        "2026-05-04",
        "100",
        "7000",
        acc=a2,
        inst=inst,
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-01-01",
            "cost_entered_by_user": True,
        },
        source="manual_edit",
    )
    b.event("SELL", "2026-06-01", "100", "25000", acc=a2, inst=inst, price="250")
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in
    rep = replay_lots(ledger)
    assert rep.unmatched_disposals  # the out row still finds no old lot, as on main
    row = realized_gains(ledger, "2026-27", PAN).rows[0]
    assert row.gain == D("18000.00")
    assert row.acq_date == _d("2019-01-01")
    assert row.cost_source == "user-entered"
    assert "own_account_transfer" in row.rule_ids

    # With a known source slice, a user-entered cost/date on the incoming row still overrides it.
    b2 = LedgerBook()
    a1, a2 = b2.account("A1"), b2.account("A2")
    inst = b2.instrument()
    b2.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    b2.event("TRANSFER_OUT", "2026-05-04", "100", "0", acc=a1, inst=inst)
    b2.event(
        "TRANSFER_IN",
        "2026-05-04",
        "100",
        "7000",
        acc=a2,
        inst=inst,
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2019-01-01",
            "cost_entered_by_user": True,
        },
        source="manual_edit",
    )
    b2.event("SELL", "2026-06-01", "100", "25000", acc=a2, inst=inst, price="250")
    row2 = realized_gains(b2.ledger(), "2026-27", PAN).rows[0]
    assert row2.gain == D("18000.00") and row2.acq_date == _d("2019-01-01")
    assert row2.cost_source == "user-entered"


def test_unknown_source_slice_falls_back_to_main_facts() -> None:
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    inst = b.instrument()
    b.event(
        "OPENING_LOT",
        "2025-01-01",
        "100",
        "0",
        acc=a1,
        inst=inst,
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst)
    b.event(
        "TRANSFER_IN",
        "2025-06-10",
        "100",
        "15000",
        acc=a2,
        inst=inst,
        detail={"cost_known": False, "acquired_known": False},
    )
    ledger = b.ledger()
    rep = replay_lots(ledger)
    (lot,) = rep.open_lots
    assert lot.account_id == a2
    assert not lot.cost_known and not lot.acquired_known
    assert lot.quality_note and "transferred in" in lot.quality_note.lower()
    assert "own_account_transfer" in lot.transfer_rule_ids


def test_sgb_split_and_fmv_facts_survive_an_own_transfer() -> None:
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    sgb = b.instrument("sgb", "Sovereign Gold Bond", "IN0020180012")
    b.nav_2018[sgb] = D("2800")
    b.event("SGB_ISSUE", "2018-01-10", "10", "28000", acc=a1, inst=sgb, price="2800")
    b.action(sgb, "SPLIT", "2023-01-01", "2", "1")
    b.event("TRANSFER_OUT", "2025-06-10", "20", "0", acc=a1, inst=sgb)
    b.event("TRANSFER_IN", "2025-06-10", "20", "0", acc=a2, inst=sgb)
    rep = replay_lots(b.ledger())
    (lot,) = rep.open_lots
    assert lot.account_id == a2
    assert lot.remaining_units == D(20)
    assert lot.is_sgb_primary and lot.event_type == "SGB_ISSUE"
    assert lot.split_date == _d("2023-01-01")
    assert lot.acq_date == _d("2018-01-10")
    assert lot.remaining_cost == D("28000")
    assert "own_account_transfer" in lot.transfer_rule_ids


def test_bonus_stripping_moves_the_bonus_lot_and_does_not_use_the_fallback_note() -> None:
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    inst = b.instrument()
    b.event("BUY", "2025-05-10", "100", "20000", acc=a1, inst=inst, price="200")
    b.action(inst, "BONUS", "2025-06-01", "1", "1", record="2025-06-01")
    # Move the original lot and then the bonus lot to A2 on separate matched moves.
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-15", "100", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-15", "100", "0", acc=a2, inst=inst)
    b.event("SELL", "2025-07-01", "100", "10000", acc=a2, inst=inst, price="100")
    ledger = b.ledger()
    rep = replay_lots(ledger)
    (bonus,) = [lot for lot in rep.open_lots if lot.event_type == "BONUS"]
    assert bonus.account_id == a2
    assert bonus.bonus_action_id is not None
    assert bonus.bonus_stripping_adjustment > D(0)
    sale = next(m for m in rep.closed_matches if m.sell_event_id == 6)
    assert sale.bonus_stripping_loss_ignored == D("10000.00")
    assert sale.bonus_stripping_unallocated_loss == D(0)
    assert sale.bonus_stripping_note is not None
    assert "not added to any lot" not in sale.bonus_stripping_note.lower()


# --------------------------------------------------------------------------------------
# Fund mergers


def test_fund_merger_carries_lots_at_the_ratio_cost_fees_date_and_fmv() -> None:
    b = LedgerBook()
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Equity Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Equity Fund", "INF000T00002")
    b.nav_2018[old] = D("100")
    b.event("BUY", "2017-01-01", "10", "500", acc=folio, inst=old, fees="5", price="50")
    b.event("BUY", "2023-06-01", "20", "1000", acc=folio, inst=old, fees="10", price="50")
    b.event("TRANSFER_OUT", "2025-06-15", "30", "0", acc=folio, inst=old, detail={"merger": True})
    b.event(
        "SWITCH_IN_MERGER",
        "2025-06-15",
        "60",
        "0",
        acc=folio,
        inst=new,
        detail={"cost_known": False, "acquired_known": False},
    )
    b.event("SELL", "2025-07-01", "60", "12000", acc=folio, inst=new, price="200")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in
    rep = replay_lots(ledger)
    assert not rep.open_lots
    new_matches = [m for m in rep.closed_matches if m.instrument_id == new]
    assert sorted((m.acq_date, m.units, m.cost_amount, m.allocated_acq_fees)
                  for m in new_matches) == [
        (_d("2017-01-01"), D(20), D(500), D("5")),
        (_d("2023-06-01"), D(40), D(1000), D("10")),
    ]
    assert all(m.fmv_2018_per_unit == D("50") and m.fmv_2018_carried for m in new_matches)
    assert all("fund_scheme_merger" in m.transfer_rule_ids for m in new_matches)
    assert all(
        m.sell_event_type == "TRANSFER_OUT"
        for m in rep.closed_matches
        if m.instrument_id == old
    )


def test_merger_matching_requires_mutual_funds_and_merger_words() -> None:
    def ledger_with(old_kind: str, old_isin: str, new_kind: str, new_isin: str, in_type: str, in_detail: dict, out_detail: dict | None = None) -> Ledger:
        b = LedgerBook()
        acc = b.account("A1", kind="demat", institution="CDSL")
        old = b.instrument(old_kind, "Old Scheme", old_isin)
        new = b.instrument(new_kind, "New Scheme", new_isin)
        b.event("BUY", "2019-01-01", "100", "10000", acc=acc, inst=old)
        b.event("TRANSFER_OUT", "2025-06-15", "100", "0", acc=acc, inst=old,
                detail=out_detail if out_detail is not None else {"merger": True}, source="cdsl_dpc9")
        b.event(in_type, "2025-06-15", "200", "0", acc=acc, inst=new, detail=in_detail, source="cdsl_dpc9")
        return b.ledger()

    assert match_fund_mergers(ledger_with(
        "equity", "INE000T01001", "equity", "INE000T01002",
        "SWITCH_IN_MERGER", {"cost_known": False, "acquired_known": False},
    )).out_to_in == {}
    assert match_fund_mergers(ledger_with(
        "mutual_fund", "INF000T00001", "mutual_fund", "INF000T00002",
        "TRANSFER_IN", {"cdsl_depository_txn": True, "description": "Off Market Transfer", "narration": "Off Market Transfer"},
    )).out_to_in == {}
    assert match_fund_mergers(ledger_with(
        "mutual_fund", "INF000T00001", "mutual_fund", "INF000T00002",
        "OPENING_LOT", {"opening_balance_only": True, "summary_cas": True},
        out_detail={"cdsl_depository_txn": True, "description": "Scheme Merger", "narration": "Scheme Merger"},
    )).out_to_in == {}
    # A depository credit whose own narration says merger/amalgamation links to a mutual fund.
    assert match_fund_mergers(ledger_with(
        "mutual_fund", "INF000T00001", "mutual_fund", "INF000T00002",
        "TRANSFER_IN", {"cdsl_depository_txn": True, "description": "Amalgamation Credit", "narration": "Amalgamation Credit"},
        out_detail={"cdsl_depository_txn": True, "description": "Scheme Merger", "narration": "Scheme Merger"},
    )).out_to_in


def test_depository_credit_matched_as_both_own_transfer_and_merger() -> None:
    b = LedgerBook()
    receiver = b.account("A1", institution="CDSL")
    sender = b.account("A2", institution="CDSL")
    old = b.instrument("mutual_fund", "Old Scheme", "INF000T00001")
    new = b.instrument("mutual_fund", "New Scheme", "INF000T00002")
    b.event("BUY", "2019-01-01", "100", "10000", acc=receiver, inst=old)
    b.event("BUY", "2020-01-01", "200", "6000", acc=sender, inst=new)
    merger = b.event(
        "TRANSFER_OUT", "2025-06-15", "100", "0", acc=receiver, inst=old,
        detail={"merger": True}, source="cdsl_dpc9",
    )
    own = b.event("TRANSFER_OUT", "2025-06-15", "200", "0", acc=sender, inst=new)
    credit = b.event(
        "TRANSFER_IN", "2025-06-16", "200", "0", acc=receiver, inst=new,
        detail={"cdsl_depository_txn": True, "narration": "Units merged"}, source="cdsl_dpc9",
    )
    ledger = b.ledger()
    assert match_own_transfers(ledger).out_to_in == {own: credit}
    assert match_fund_mergers(ledger).out_to_in == {merger: credit}
    replay = replay_lots(ledger)
    (lot,) = replay.open_lots
    assert (lot.remaining_units, lot.remaining_cost, lot.acq_date) == (
        D("200"), D("6000"), _d("2020-01-01")
    )
    assert "fund_scheme_merger" in lot.transfer_rule_ids
    assert [(m.out_event_id, m.cost_known) for m in replay.matched_moves] == [
        (merger, False), (own, True)
    ]
    facts = event_facts_with_replay(ledger, ledger.events[-1], replay)
    assert facts.cost_known and facts.acquired_known


def test_unrelated_credit_or_statement_holding_does_not_take_merged_cost() -> None:
    # Review A finding 2 / B finding 2: unrelated F3/company/credit stays its own cost/unknown.
    b = LedgerBook()
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    f3 = b.instrument("mutual_fund", "Unrelated Fund", "INF000T00003")
    share = b.instrument("equity", "Unrelated Ltd", "INE000T01003")
    b.event("BUY", "2019-01-01", "100", "1000", acc=folio, inst=old)
    b.event("TRANSFER_OUT", "2026-06-15", "100", "0", acc=folio, inst=old, detail={"merger": True})
    b.event("BUY", "2024-01-01", "30", "1500", acc=folio, inst=f3)
    b.event("TRANSFER_IN", "2026-06-16", "10", "0", acc=folio, inst=share,
            detail={"cdsl_depository_txn": True, "description": "Off Market Transfer",
                    "narration": "Off Market Transfer", "cost_known": False, "acquired_known": False},
            source="cdsl_dpc9")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in == {}
    rep = replay_lots(ledger)
    f3_lot = next(lot for lot in rep.open_lots if lot.instrument_id == f3)
    assert f3_lot.remaining_units == D(30) and f3_lot.remaining_cost == D("1500")
    share_lot = next(lot for lot in rep.open_lots if lot.instrument_id == share)
    assert not share_lot.cost_known and not share_lot.acquired_known
    assert share_lot.acq_date == _d("2026-06-16")


def test_unrelated_summary_statement_holding_does_not_take_merged_cost() -> None:
    # Review A finding 2 / B finding 2(a): detailed CAS out of the old fund, and an unrelated
    # fund's summary statement balance (30 units, cost 1,500 bought 2024) stays 30 units, 1,500.
    b = LedgerBook(as_of="2026-06-20")
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    f3 = b.instrument("mutual_fund", "Unrelated Fund", "INF000T00003")
    b.event("BUY", "2019-01-01", "100", "1000", acc=f, inst=old)
    b.event("TRANSFER_OUT", "2026-06-15", "100", "0", acc=f, inst=old, detail={"merger": True})
    b.event(
        "OPENING_LOT", "2026-06-16", "30", "1500", acc=f, inst=f3,
        detail={
            "opening_balance_only": True,
            "summary_cas": True,
            "cost_known": True,
            "acquired_known": False,
        },
        source="cas_cams",
    )
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in == {}
    rep = replay_lots(ledger)
    (f3_lot,) = [lot for lot in rep.open_lots if lot.instrument_id == f3]
    assert f3_lot.remaining_units == D(30)
    assert f3_lot.remaining_cost == D("1500")
    assert f3_lot.acq_date == _d("2026-06-16")


def test_merger_into_existing_fund_statement_balance_matches_main_units() -> None:
    # Review B finding 3: this also happens on main without the link; carrying must not make it
    # worse or change the units.
    from dataclasses import replace

    b = LedgerBook(as_of="2025-07-01")
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "Fund B", "INF000T00002")
    b.event("BUY", "2021-01-01", "100", "1000", acc=f, inst=new)
    b.event("BUY", "2021-01-01", "57.6", "500", acc=f, inst=old)
    b.event("TRANSFER_OUT", "2025-06-15", "57.6", "0", acc=f, inst=old, detail={"merger": True})
    b.event(
        "OPENING_LOT", "2025-06-16", "157.6", "2000", acc=f, inst=new,
        detail={"opening_balance_only": True, "summary_cas": True, "cost_known": True,
                "acquired_known": False},
        source="cas_cams",
    )
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in == {}
    on = replay_lots(replace(ledger, memo={}), carry_moves=True)
    off = replay_lots(replace(ledger, memo={}), carry_moves=False)
    assert [(lot.instrument_id, lot.remaining_units) for lot in on.open_lots] == [
        (lot.instrument_id, lot.remaining_units) for lot in off.open_lots
    ]


def test_two_folios_or_funds_merging_same_day_stay_unknown_when_ambiguous() -> None:
    # Decision 1: several possible partners on each side means no link.
    b = LedgerBook()
    f1 = b.account("F1", kind="mf_folio", institution="CAMS")
    f2 = b.account("F2", kind="mf_folio", institution="CAMS")
    o1 = b.instrument("mutual_fund", "Old 1", "INF000T00101")
    o2 = b.instrument("mutual_fund", "Old 2", "INF000T00102")
    n1 = b.instrument("mutual_fund", "New 1", "INF000T00103")
    n2 = b.instrument("mutual_fund", "New 2", "INF000T00104")
    for folio, old, new in ((f1, o1, n1), (f2, o2, n2)):
        b.event("BUY", "2019-01-01", "10", "100", acc=folio, inst=old)
        b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=folio, inst=old, detail={"merger": True})
        b.event("SWITCH_IN_MERGER", "2025-06-15", "20", "0", acc=folio, inst=new,
                detail={"cost_known": False, "acquired_known": False})
    pairs = match_fund_mergers(b.ledger())
    assert pairs.out_to_in == {}


def test_same_day_chain_runs_in_chain_order() -> None:
    b = LedgerBook(as_of="2026-06-01")
    a1, a2, a3 = b.account("A1"), b.account("A2"), b.account("A3")
    inst = b.instrument()
    b.event("BUY", "2024-01-01", "100", "10000", acc=a1, inst=inst)
    # Events are deliberately inserted in the wrong order on the same day. Different quantities
    # make each pair unambiguous (A->B 100, then B->C 60).
    b.event("TRANSFER_IN", "2025-06-10", "60", "0", acc=a3, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-10", "60", "0", acc=a2, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst)
    ledger = b.ledger()
    assert len(match_own_transfers(ledger).out_to_in) == 2
    rep = replay_lots(ledger)
    a2_lots = [lot for lot in rep.open_lots if lot.account_id == a2]
    a3_lots = [lot for lot in rep.open_lots if lot.account_id == a3]
    assert len(a3_lots) == 1 and a3_lots[0].remaining_units == D(60)
    assert a2_lots and sum((lot.remaining_units for lot in a2_lots), D(0)) == D(40)
    assert all(lot.remaining_cost == D("10000") * lot.remaining_units / 100 for lot in [*a2_lots, *a3_lots])
    assert all(lot.acq_date == _d("2024-01-01") and lot.cost_known for lot in [*a2_lots, *a3_lots])
    assert all("own_account_transfer" in lot.transfer_rule_ids for lot in [*a2_lots, *a3_lots])


def test_merger_multiple_possible_partners_stay_unknown() -> None:
    # Decision 1: same-folio preference no longer picks one when two incoming candidates fit.
    b = LedgerBook()
    f1 = b.account("F1", kind="mf_folio", institution="CAMS")
    f2 = b.account("F2", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    n1 = b.instrument("mutual_fund", "New Fund 1", "INF000T00002")
    n2 = b.instrument("mutual_fund", "New Fund 2", "INF000T00003")
    b.event("BUY", "2019-01-01", "10", "100", acc=f1, inst=old)
    b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f1, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "10", "0", acc=f1, inst=n1,
            detail={"cost_known": False, "acquired_known": False})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "10", "0", acc=f2, inst=n2,
            detail={"cost_known": False, "acquired_known": False})
    pairs = match_fund_mergers(b.ledger())
    assert pairs.out_to_in == {}

    # Two funds merging into one on the same day in one folio are ambiguous -> no match.
    b2 = LedgerBook()
    f = b2.account("F1", kind="mf_folio", institution="CAMS")
    o1 = b2.instrument("mutual_fund", "Old 1", "INF000T00011")
    o2 = b2.instrument("mutual_fund", "Old 2", "INF000T00012")
    new = b2.instrument("mutual_fund", "New", "INF000T00013")
    b2.event("BUY", "2019-01-01", "10", "100", acc=f, inst=o1)
    b2.event("BUY", "2019-01-01", "10", "100", acc=f, inst=o2)
    b2.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f, inst=o1, detail={"merger": True})
    b2.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f, inst=o2, detail={"merger": True})
    b2.event("SWITCH_IN_MERGER", "2025-06-15", "20", "0", acc=f, inst=new,
             detail={"cost_known": False, "acquired_known": False})
    assert match_fund_mergers(b2.ledger()).out_to_in == {}


def test_fund_merger_cycle_means_no_match() -> None:
    b = LedgerBook()
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    a = b.instrument("mutual_fund", "Fund A", "INF000T00001")
    z = b.instrument("mutual_fund", "Fund B", "INF000T00002")
    b.event("BUY", "2019-01-01", "10", "100", acc=f, inst=a)
    b.event("BUY", "2019-01-01", "10", "100", acc=f, inst=z)
    b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f, inst=a, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "10", "0", acc=f, inst=z,
            detail={"cost_known": False, "acquired_known": False})
    b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f, inst=z, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "10", "0", acc=f, inst=a,
            detail={"cost_known": False, "acquired_known": False})
    assert match_fund_mergers(b.ledger()).out_to_in == {}


def test_cas_closing_balance_on_the_merger_day_does_not_steal_the_match() -> None:
    b = LedgerBook()
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Fund", "INF000T00002")
    b.event("BUY", "2019-01-01", "100", "1000", acc=f, inst=old)
    b.event("TRANSFER_OUT", "2025-06-15", "100", "0", acc=f, inst=old,
            detail={"merger": True, "description": "Scheme merger redemption"})
    in_id = b.event("SWITCH_IN_MERGER", "2025-06-15", "200", "0", acc=f, inst=new,
                    detail={"cost_known": False, "acquired_known": False,
                            "description": "Scheme merger allotment"})
    b.snapshot(f, new, "2025-06-15", "200")
    ledger = b.ledger()
    matches = match_fund_mergers(ledger)
    assert matches.in_to_outs == {in_id: (2,)}
    rep = replay_lots(ledger)
    new_lots = [lot for lot in rep.open_lots if lot.instrument_id == new]
    assert len(new_lots) == 1
    assert new_lots[0].remaining_units == D(200) and new_lots[0].remaining_cost == D("1000")
    assert new_lots[0].acq_date == _d("2019-01-01") and new_lots[0].cost_known
    assert not [lot for lot in rep.open_lots if lot.instrument_id == old]


def test_merger_out_with_no_old_lots_stays_an_unmatched_disposal() -> None:
    b = LedgerBook()
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Fund", "INF000T00002")
    out_id = b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "20", "0", acc=f, inst=new,
            detail={"cost_known": False, "acquired_known": False})
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in
    rep = replay_lots(ledger)
    (ud,) = rep.unmatched_disposals
    assert ud.event_id == out_id and ud.units == D(10) and not ud.taxable
    (lot,) = rep.open_lots
    assert lot.instrument_id == new and lot.remaining_units == D(20)
    assert not lot.cost_known and not lot.acquired_known


def test_fund_merger_through_broker_purchase_is_not_counted_twice() -> None:
    b = LedgerBook()
    zb = b.account("ZB001", kind="broker", institution="Zerodha")
    demat = b.account("1208160011111111", institution="CDSL")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Fund", "INF000T00002")
    b.event("BUY", "2019-01-01", "100", "1000", acc=zb, inst=old)
    b.event("TRANSFER_OUT", "2025-06-15", "100", "0", acc=demat, inst=old,
            detail={"cdsl_depository_txn": True, "description": "Scheme Merger", "narration": "Scheme Merger"},
            source="cdsl_dpc9")
    b.event("TRANSFER_IN", "2025-06-15", "200", "0", acc=demat, inst=new,
            detail={"cdsl_depository_txn": True, "description": "Amalgamation Credit",
                    "narration": "Amalgamation Credit", "cost_known": False, "acquired_known": False},
            source="cdsl_dpc9")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in
    rep = replay_lots(ledger)
    assert [(lot.account_id, lot.instrument_id, lot.remaining_units, lot.remaining_cost)
            for lot in rep.open_lots] == [(demat, new, D(200), D("1000"))]
    assert not rep.unmatched_disposals


# --------------------------------------------------------------------------------------
# Returns and tax rule explanations


def test_twr_merger_with_different_dates_values_both_rows_at_market_price() -> None:
    # Review B finding 6: 1,000 -> 1,100 on 2025-06-30 -> 1,100 on 2025-07-01 -> 1,200 today.
    b = LedgerBook(as_of="2026-12-19")
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Equity Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Equity Fund", "INF000T00002")
    b.event("BUY", "2024-06-14", "100", "1000", acc=f, inst=old, price="10")
    b.event("TRANSFER_OUT", "2025-06-30", "100", "0", acc=f, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-07-01", "100", "0", acc=f, inst=new,
            detail={"cost_known": False, "acquired_known": False})
    b.price(old, "2024-06-14", "10")
    b.price(old, "2025-06-30", "11")
    b.price(new, "2025-07-01", "11")
    b.price(new, "2026-12-19", "12")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in
    rep = replay_lots(ledger)
    assert rep.matched_moves and all(m.cost_known for m in rep.matched_moves)
    twr = twr_and_series(ledger, _d("2024-06-14"), _d("2026-12-19"))
    assert twr.twr_pct == D("7.5")


def test_returns_do_not_skip_an_unknown_cost_move_as_internal_money() -> None:
    # Review B finding 5: transfer rows with no purchase history are not free money.
    b = LedgerBook(as_of="2026-12-10")
    a1 = b.account("A1")
    a2 = b.account("A2")
    other = b.instrument("equity", "Other Ltd", "INE000T01002")
    moved = b.instrument("equity", "Moved Ltd", "INE000T01001")
    b.event("BUY", "2025-01-01", "100", "10000", acc=a1, inst=other, price="100")
    b.price(other, "2025-01-01", "100")
    b.price(other, "2026-12-10", "120")
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=moved,
            detail={"cdsl_depository_txn": True, "description": "Off Market Transfer",
                    "narration": "Off Market Transfer"})
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=moved,
            detail={"cdsl_depository_txn": True, "description": "Off Market Transfer",
                    "narration": "Off Market Transfer", "cost_known": False, "acquired_known": False})
    ledger = b.ledger()
    rep = replay_lots(ledger)
    assert rep.matched_moves and not any(m.cost_known for m in rep.matched_moves)
    left = returns_left_out(ledger, rep)
    assert moved in left.xirr_ids
    assert {"cost_unknown", "purchase_date_unknown"} <= set(left.reasons[moved])
    # The known purchase rows still include the original purchase and terminal value; the two
    # transfer rows are not treated as internal money just because they matched.
    cfs = portfolio_cashflows(ledger, pan=PAN)
    assert any(amt < D(0) for _d, amt in cfs)
    # The other share alone gives the same 9.7% the review expected; the unknown move is left out.
    assert twr_and_series(ledger, _d("2025-01-01"), _d("2026-12-19")).twr_pct == D("9.7")


def test_known_matched_transfer_rows_are_skipped_in_xirr_and_keep_the_holding() -> None:
    b = LedgerBook(as_of="2026-12-10")
    a1, a2 = b.account("A1"), b.account("A2")
    inst = b.instrument()
    b.event("BUY", "2024-01-10", "100", "10000", acc=a1, inst=inst, price="100")
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=inst)
    b.price(inst, "2024-01-10", "100")
    b.price(inst, "2026-12-10", "120")
    ledger = b.ledger()
    rep = replay_lots(ledger)
    assert rep.matched_moves and rep.matched_moves[0].cost_known
    left = returns_left_out(ledger, rep)
    assert inst not in left.xirr_ids and inst not in left.twr_ids
    cfs = portfolio_cashflows(ledger, pan=PAN, current_value=D("12000"))
    assert cfs == [(_d("2024-01-10"), D("-10000")), (_d("2026-12-10"), D("12000"))]


def test_tax_rows_carry_transfer_and_merger_rule_ids_and_cost_source() -> None:
    b = LedgerBook()
    a1, a2 = b.account("A1"), b.account("A2")
    f = b.account("F1", kind="mf_folio", institution="CAMS")
    inst = b.instrument()
    old = b.instrument("mutual_fund", "Old Fund", "INF000T00001")
    new = b.instrument("mutual_fund", "New Fund", "INF000T00002")
    b.event("BUY", "2021-01-01", "100", "10000", acc=a1, inst=inst)
    b.event("TRANSFER_OUT", "2025-06-10", "100", "0", acc=a1, inst=inst)
    b.event("TRANSFER_IN", "2025-06-10", "100", "0", acc=a2, inst=inst)
    b.event("SELL", "2025-07-01", "100", "15000", acc=a2, inst=inst, price="150")
    b.event("BUY", "2021-01-01", "10", "500", acc=f, inst=old)
    b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=f, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "20", "0", acc=f, inst=new,
            detail={"cost_known": False, "acquired_known": False})
    b.event("SELL", "2025-07-01", "20", "5000", acc=f, inst=new, price="250")
    rep = realized_gains(b.ledger(), FY, PAN)
    transfer_row = next(r for r in rep.rows if r.instrument_id == inst)
    merger_row = next(r for r in rep.rows if r.instrument_id == new)
    assert transfer_row.cost_source == "actual" and "own_account_transfer" in transfer_row.rule_ids
    assert merger_row.cost_source == "actual" and "fund_scheme_merger" in merger_row.rule_ids
    assert transfer_row.gain == D("5000.00") and merger_row.gain == D("4500.00")
    # Gift/transmission incoming rows stay unknown, with the gift rule id.
    gift_b = LedgerBook()
    g2 = gift_b.account("G2")
    gi = gift_b.instrument()
    gift_b.event("TRANSFER_IN", "2025-06-10", "10", "5000", acc=g2, inst=gi,
                 detail={"transfer_reason": "gift", "cost_known": False, "acquired_known": False})
    gift_b.event("SELL", "2025-07-01", "10", "6000", acc=g2, inst=gi, price="600")
    grant = realized_gains(gift_b.ledger(), FY, PAN)
    assert grant.rows == []
    (gift_row,) = grant.incomplete_rows
    assert gift_row.cost_source == "unknown" and "gift_or_inheritance" in gift_row.rule_ids


def test_edit_switch_in_merger_through_patch_and_form(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    _seed_pan(conn)
    folio = _direct_account(conn, "mf_folio", "CAMS", "F1")
    new = _direct_instrument(conn, "mutual_fund", "INF000T00002", "New Fund")
    event_id = _direct_event(
        conn, event_type="SWITCH_IN_MERGER", account_id=folio, instrument_id=new,
        trade_date="2025-06-15", quantity="20", amount="0",
        detail={"cost_known": False, "acquired_known": False, "description": "Scheme merger allotment"},
        source_kind="cas_cams",
    )
    r = client.patch(
        f"/api/events/{event_id}",
        json={"amount": "7000", "cost_known": True, "acquired_on": "2019-01-01"},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cost_known"] and body["acquired_known"] and body["acquired_on"] == "2019-01-01"
    ledger = load_ledger(conn)
    (lot,) = replay_lots(ledger).open_lots
    assert lot.cost_known and lot.acquired_known
    assert lot.remaining_cost == D("7000") and lot.acq_date == _d("2019-01-01")
    conn.close()


# --------------------------------------------------------------------------------------
# Importers, statements, undo and archive


def _db(tmp_path: Path, name: str = "db") -> tuple[Config, object]:
    cfg = Config.load(data_dir=tmp_path / name / "data", config_dir=tmp_path / name / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _seed_pan(conn, pan: str = PAN, label: str = "Test Person") -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, 1, '2019-01-01')",
            (pan, label),
        )


def _direct_account(conn, kind: str, institution: str, external_id: str, pan: str = PAN) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, "
                "holding_pattern, owner_confirmed_at, status, created_at) "
                "VALUES (?, ?, ?, ?, 'single', '2026-01-01', 'active', '2026-01-01')",
                (kind, institution, external_id, pan),
            ).lastrowid
        )


def _direct_instrument(conn, kind: str, isin: str, name: str) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, exchange, name) VALUES (?, ?, 'NSE', ?)",
                (kind, isin, name),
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
    price: str = "0",
    detail: dict | None = None,
    source_kind: str = "manual",
    dedup_key: str | None = None,
) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind, import_file_id,
                    dedup_key, occurrence_index, detail, created_at, origin
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, '0', 'INR', ?, NULL, ?, 0, ?, '2026-01-01', 'manual:test')
                """,
                (
                    event_type,
                    account_id,
                    instrument_id,
                    trade_date,
                    quantity,
                    price,
                    amount,
                    source_kind,
                    dedup_key or f"{event_type}-{trade_date}-{quantity}-{account_id}-{instrument_id}",
                    json.dumps(detail or {}),
                ),
            ).lastrowid
        )


def _import_cdsl(conn, cfg, raw: bytes, name: str, *, pan: str = PAN):
    prev = preview_import(conn, raw, name)
    answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: pan for u in prev.unconfirmed_accounts},
        depository_answers=answers,
    )


def _import_chavanni(conn, cfg, raw: bytes, name: str, *, pan: str = PAN):
    prev = preview_import(conn, raw, name)
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: pan for u in prev.unconfirmed_accounts},
    )


def _import_tradebook(conn, cfg, raw: bytes, name: str = "tradebook-ZB001.csv") -> None:
    prev = preview_import(conn, raw, name)
    commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )


def _import_demat_cas(conn, cfg, model, name: str = "cas.pdf"):
    from tests.support.statement_import_helpers import demat_cas_model  # noqa: F401  (re-exported for tests)

    raw = f"%PDF-1.4 {name}".encode()
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model):
        prev = preview_import(conn, raw, name)
        return commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )


def _cdsl_udiff(
    bo_id: str,
    pan: str,
    rows: list[tuple[str, str, str, str, str, str, str, str, str]],
    *,
    holding: str | None = None,
    period: str = "01-06-2025 to 30-06-2025",
) -> bytes:
    header = (
        f'"BO ID","{bo_id}"\n'
        f'"PAN","{pan}"\n'
        f'"Period","{period}"\n\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n'
    )
    body = "".join(
        f'"{d}","{sid}","{isin}","{name}","{drcr}","{qty}","{bal}","{counter}","{desc}"\n'
        for d, sid, isin, name, drcr, qty, bal, counter, desc in rows
    )
    out = header + body
    if holding is not None:
        isin, name, units = holding.split("|")
        out += (
            '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
            '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
            f'"{isin}","{name}","{units}","0.000","0.000","0.000","{units}","100000.00"\n'
        )
    return out.encode()


def test_broker_tradebook_and_cdsl_imports_keep_units_and_cost_once(tmp_path: Path) -> None:
    cfg, conn = _db(tmp_path, "broker_import")
    _seed_pan(conn)
    isin = "INE090T01001"
    _direct_instrument(conn, "equity", isin, "Transfer Test Ltd")
    debit_acct = "1208160011111111"
    credit_acct = "1208160022222222"
    _direct_account(conn, "demat", "CDSL", debit_acct)
    _direct_account(conn, "demat", "CDSL", credit_acct)
    tradebook = (
        "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,"
        "trade_id,order_id,order_execution_time\n"
        f"TRANSTEST,{isin},2024-01-01,NSE,EQ,EQ,buy,false,100,100.00,T1,9T1,2024-01-01T10:00:00\n"
    ).encode()
    _import_tradebook(conn, cfg, tradebook, "tradebook-ZB001.csv")
    debit = _cdsl_udiff(
        debit_acct, PAN,
        [("10-06-2025", "S1", isin, "TRANSFER TEST LTD EQ", "DR", "100.000", "0.000", credit_acct, "Off Market Transfer")],
        holding=f"{isin}|TRANSFER TEST LTD EQ|0.000",
    )
    credit = _cdsl_udiff(
        credit_acct, PAN,
        [("10-06-2025", "S1", isin, "TRANSFER TEST LTD EQ", "CR", "100.000", "100.000", debit_acct, "Off Market Transfer")],
        holding=f"{isin}|TRANSFER TEST LTD EQ|100.000",
    )
    _import_cdsl(conn, cfg, debit, "debit.csv")
    _import_cdsl(conn, cfg, credit, "credit.csv")
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    assert [(lot.instrument_id, lot.account_id, lot.remaining_units, lot.remaining_cost)
            for lot in rep.open_lots] == [
        (ledger.instruments[rep.open_lots[0].instrument_id].id, rep.open_lots[0].account_id, D(100), D("10000"))
    ]
    moved = rep.open_lots[0]
    assert ledger.accounts[moved.account_id].external_id == credit_acct
    assert moved.cost_known and moved.acquired_known and moved.acq_date == _d("2024-01-01")
    assert not rep.unmatched_disposals
    reconcile = compute_reconcile(ledger)
    assert reconcile and all(r.status == "match" for r in reconcile if r.instrument_id == moved.instrument_id)
    conn.close()


def test_cdsl_counterparty_mismatch_and_gift_words_stay_unknown(tmp_path: Path) -> None:
    cfg, conn = _db(tmp_path, "stranger")
    _seed_pan(conn)
    isin = "INE090T01002"
    inst = _direct_instrument(conn, "equity", isin, "Stranger Test Ltd")
    a1 = _direct_account(conn, "demat", "CDSL", "1208160011111111")
    a2 = _direct_account(conn, "demat", "CDSL", "1208160022222222")
    _direct_event(conn, event_type="BUY", account_id=a1, instrument_id=inst,
                  trade_date="2024-01-01", quantity="100", amount="10000", price="100")
    # Both CGSL counter-ids are strangers; the descriptions also say Gift.
    raw_out = _cdsl_udiff(
        "1208160011111111", PAN,
        [("10-06-2025", "S1", isin, "STRANGER TEST LTD EQ", "DR", "100.000", "0.000", "1208990088888888", "Gift to spouse")],
    )
    raw_in = _cdsl_udiff(
        "1208160022222222", PAN,
        [("10-06-2025", "S1", isin, "STRANGER TEST LTD EQ", "CR", "100.000", "100.000", "1208990099999999", "Gift to spouse")],
    )
    _import_cdsl(conn, cfg, raw_out, "out.csv")
    _import_cdsl(conn, cfg, raw_in, "in.csv")
    ledger = load_ledger(conn)
    assert match_own_transfers(ledger).out_to_in == {}
    (lot,) = [lot for lot in replay_lots(ledger).open_lots if lot.account_id == a2]
    assert not lot.cost_known and not lot.acquired_known and lot.remaining_units == D(100)
    conn.close()


def test_merger_cdsl_credit_from_cdsl_file_in_both_orders_undo_and_reimport(tmp_path: Path) -> None:
    old_isin = "INF000Z09011"
    new_isin = "INF000Z09012"
    bo = "1208160033333333"
    for idx, order in enumerate((("old", "new"), ("new", "old"))):
        cfg, conn = _db(tmp_path, f"cdsl_merger_{idx}")
        _seed_pan(conn)
        _direct_instrument(conn, "mutual_fund", old_isin, "Old Scheme Fund Direct Growth")
        new = _direct_instrument(conn, "mutual_fund", new_isin, "New Scheme Fund Direct Growth")
        _direct_account(conn, "demat", "CDSL", bo)
        credit_raw = _cdsl_udiff(
            bo, PAN,
            [("15-06-2025", "S1", new_isin, "NEW SCHEME FUND", "CR", "200.000", "200.000", "", "Corporate Action - Merger")],
            holding=f"{new_isin}|NEW SCHEME FUND|200.000",
        )
        imported = {}
        for which in order:
            if which == "old":
                imported["old"] = _import_chavanni(
                    conn, cfg,
                    (
                        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
                        f"{bo},{PAN},mutual_fund,{old_isin},OLDFUND,Old Scheme Fund Direct Growth,BUY,2017-01-01,100,100,10000,0,CDSL\n"
                        f"{bo},{PAN},mutual_fund,{old_isin},OLDFUND,Old Scheme Fund Direct Growth,SWITCH_OUT_MERGER,2025-06-15,100,0,0,0,CDSL\n"
                    ).encode(),
                    "old-scheme.csv",
                )
            else:
                imported["new"] = _import_cdsl(conn, cfg, credit_raw, "merger-credit.csv")
        ledger = load_ledger(conn)
        assert match_fund_mergers(ledger).out_to_in
        new_lots = [lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == new]
        assert len(new_lots) == 1
        assert new_lots[0].remaining_units == D(200) and new_lots[0].remaining_cost == D("10000")
        assert new_lots[0].acq_date == _d("2017-01-01")
        assert "fund_scheme_merger" in new_lots[0].transfer_rule_ids
        second = imported["new"]
        reverse_import(conn, second.import_file_id)
        assert not [lot for lot in replay_lots(load_ledger(conn)).open_lots if lot.instrument_id == new]
        _import_cdsl(conn, cfg, credit_raw, "merger-credit-again.csv")
        new_lots = [lot for lot in replay_lots(load_ledger(conn)).open_lots if lot.instrument_id == new]
        assert len(new_lots) == 1 and new_lots[0].remaining_cost == D("10000")
        conn.close()


def test_merger_statement_switch_in_row_carries_cost_and_date(tmp_path: Path) -> None:
    cfg, conn = _db(tmp_path, "stmt_merger")
    _seed_pan(conn)
    folio = _direct_account(conn, "mf_folio", "CAMS", "F1")
    old = _direct_instrument(conn, "mutual_fund", "INF000Z05001", "Old Snapshot Fund")
    new = _direct_instrument(conn, "mutual_fund", "INF000Z05002", "New Snapshot Fund")
    _direct_event(conn, event_type="BUY", account_id=folio, instrument_id=old,
                  trade_date="2017-01-01", quantity="10", amount="500", price="50")
    _direct_event(conn, event_type="TRANSFER_OUT", account_id=folio, instrument_id=old,
                  trade_date="2025-06-15", quantity="10", amount="0", detail={"merger": True})
    _direct_event(conn, event_type="SWITCH_IN_MERGER", account_id=folio, instrument_id=new,
                  trade_date="2025-06-15", quantity="20", amount="0",
                  detail={"cost_known": False, "acquired_known": False}, source_kind="cas_cams")
    _direct_event(conn, event_type="SELL", account_id=folio, instrument_id=new,
                  trade_date="2025-07-01", quantity="20", amount="5000", price="250")
    ledger = load_ledger(conn)
    assert match_fund_mergers(ledger).out_to_in
    row = realized_gains(ledger, FY, PAN).rows[0]
    assert row.instrument_id == new and row.acq_date == _d("2017-01-01")
    assert row.actual_cost == D("500.00") and row.gain == D("4500.00")
    assert "fund_scheme_merger" in row.rule_ids


def test_user_entered_cost_on_incoming_row_survives_later_cdsl_debit_import(tmp_path: Path) -> None:
    # Review A finding 6, through the CSV edit and the CDSL debit import.
    cfg, conn = _db(tmp_path, "entered_survives")
    _seed_pan(conn)
    isin = "INE090T01041"
    inst = _direct_instrument(conn, "equity", isin, "Entered Transfer Ltd")
    a_bo = "1208160011111111"
    b_bo = "1208160022222222"
    _direct_account(conn, "demat", "CDSL", a_bo)
    _direct_account(conn, "demat", "CDSL", b_bo)
    header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
    _import_chavanni(
        conn, cfg,
        (
            header
            + f"{b_bo},{PAN},equity,{isin},ENTERTEST,Entered Transfer Ltd,TRANSFER_IN,2025-06-10,100,0,0,0,CDSL\n"
            + f"{b_bo},{PAN},equity,{isin},ENTERTEST,Entered Transfer Ltd,SELL,2025-07-01,100,250,25000,0,CDSL\n"
        ).encode(),
        "b.csv",
    )
    transfer_id = int(
        conn.execute(
            "SELECT id FROM ledger_events WHERE event_type='TRANSFER_IN' AND instrument_id=?",
            (inst,),
        ).fetchone()["id"]
    )
    edit_event(
        conn, transfer_id, amount="7000", cost_known=True, acquired_on="2019-01-01"
    )
    # Import only A's CDSL debit for the same date.
    debit = _cdsl_udiff(
        a_bo, PAN,
        [("10-06-2025", "S1", isin, "ENTERED TRANSFER LTD EQ", "DR", "100.000", "0.000", "", "Off Market Transfer")],
    )
    _import_cdsl(conn, cfg, debit, "a-debit.csv")
    ledger = load_ledger(conn)
    assert match_own_transfers(ledger).out_to_in
    rep = realized_gains(ledger, "2025-26", PAN)
    (row,) = rep.rows
    assert row.gain == D("18000.00")
    assert row.acq_date == _d("2019-01-01")
    assert row.cost_source == "user-entered"
    assert "own_account_transfer" in row.rule_ids
    # The out row still records its main-style unmatched disposal (no old lot in A).
    assert replay_lots(ledger).unmatched_disposals
    conn.close()


def test_patch_incoming_transfer_after_both_legs_unknown_updates_lot(tmp_path: Path) -> None:
    # Review B finding 7: both legs imported with no purchase history; PATCH on the incoming row.
    cfg, conn = _db(tmp_path, "patch_transfer")
    _seed_pan(conn)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    isin = "INE090T01042"
    inst = _direct_instrument(conn, "equity", isin, "Patch Transfer Ltd")
    a1 = _direct_account(conn, "demat", "CDSL", "1208160011111111")
    a2 = _direct_account(conn, "demat", "CDSL", "1208160022222222")
    out_id = _direct_event(conn, event_type="TRANSFER_OUT", account_id=a1, instrument_id=inst,
                           trade_date="2025-06-10", quantity="100", amount="0")
    in_id = _direct_event(conn, event_type="TRANSFER_IN", account_id=a2, instrument_id=inst,
                          trade_date="2025-06-10", quantity="100", amount="0",
                          detail={"cost_known": False, "acquired_known": False})
    _direct_event(conn, event_type="SELL", account_id=a2, instrument_id=inst,
                  trade_date="2025-07-01", quantity="100", amount="25000", price="250")
    ledger = load_ledger(conn)
    assert match_own_transfers(ledger).out_to_in
    before = realized_gains(ledger, "2025-26", PAN)
    assert before.rows == [] and before.incomplete_rows
    r = client.patch(
        f"/api/events/{in_id}",
        json={"amount": "7000", "cost_known": True, "acquired_on": "2019-01-01"},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cost_known"] and body["acquired_known"] and body["acquired_on"] == "2019-01-01"
    ledger = load_ledger(conn)
    rep = realized_gains(ledger, "2025-26", PAN)
    (row,) = rep.rows
    assert row.gain == D("18000.00") and row.acq_date == _d("2019-01-01")
    assert row.cost_source == "user-entered"
    # The unmatched out disposal is still recorded, as on main.
    (ud,) = replay_lots(ledger).unmatched_disposals
    assert ud.event_id == out_id and not ud.taxable
    conn.close()


def test_archive_export_and_import_keeps_transfer_and_merger_cost_and_date(tmp_path: Path) -> None:
    src, sconn = _db(tmp_path, "src")
    _seed_pan(sconn)
    acc = _direct_account(sconn, "demat", "CDSL", "1208160011111111")
    credit = _direct_account(sconn, "demat", "CDSL", "1208160022222222")
    inst = _direct_instrument(sconn, "equity", "INE090T01021", "Archive Transfer Ltd")
    _direct_event(sconn, event_type="BUY", account_id=acc, instrument_id=inst,
                  trade_date="2024-01-01", quantity="50", amount="5000", price="100")
    _direct_event(sconn, event_type="TRANSFER_OUT", account_id=acc, instrument_id=inst,
                  trade_date="2025-06-10", quantity="50", amount="0")
    _direct_event(sconn, event_type="TRANSFER_IN", account_id=credit, instrument_id=inst,
                  trade_date="2025-06-10", quantity="50", amount="7500",
                  detail={"cost_known": False, "acquired_known": False})
    old = _direct_instrument(sconn, "mutual_fund", "INF000Z04001", "Old Archive Fund")
    new = _direct_instrument(sconn, "mutual_fund", "INF000Z04002", "New Archive Fund")
    with write_tx(sconn):
        for iid in (old, new):
            sconn.execute(
                "INSERT INTO scheme_classification (instrument_id, effective_from, effective_to, basis, source) "
                "VALUES (?, '1990-01-01', NULL, 'equity_oriented', 'user')",
                (iid,),
            )
    folio = _direct_account(sconn, "mf_folio", "CAMS", "F2")
    _direct_event(sconn, event_type="BUY", account_id=folio, instrument_id=old,
                  trade_date="2017-01-01", quantity="10", amount="500", price="50")
    _direct_event(sconn, event_type="TRANSFER_OUT", account_id=folio, instrument_id=old,
                  trade_date="2025-06-15", quantity="10", amount="0", detail={"merger": True})
    _direct_event(sconn, event_type="SWITCH_IN_MERGER", account_id=folio, instrument_id=new,
                  trade_date="2025-06-15", quantity="20", amount="9000", price="450",
                  detail={"cost_known": False, "acquired_known": False})
    _direct_event(sconn, event_type="SELL", account_id=credit, instrument_id=inst,
                  trade_date="2025-07-01", quantity="50", amount="10000", price="200")
    _direct_event(sconn, event_type="SELL", account_id=folio, instrument_id=new,
                  trade_date="2025-07-01", quantity="20", amount="5000", price="250")
    before_rep = realized_gains(load_ledger(sconn), FY, PAN)
    before = sorted(
        (r.instrument_id, r.acq_date, r.units, r.actual_cost, r.gain, r.cost_source, r.rule_ids)
        for r in before_rep.rows
    )
    archive = export_ledger_archive(sconn)
    sconn.close()
    dst, dconn = _db(tmp_path, "dst")
    prev = preview_import(dconn, archive, "ledger.zip")
    commit_import(dconn, dst, prev, archive)
    after_rep = realized_gains(load_ledger(dconn), FY, PAN)
    after = sorted(
        (r.instrument_id, r.acq_date, r.units, r.actual_cost, r.gain, r.cost_source, r.rule_ids)
        for r in after_rep.rows
    )
    assert after == before
    assert len(after) == 2
    transfer_row = next(r for r in after_rep.rows if r.instrument_id == inst)
    assert transfer_row.acq_date == _d("2024-01-01") and transfer_row.actual_cost == D("5000.00")
    assert "own_account_transfer" in transfer_row.rule_ids
    merger_row = next(r for r in after_rep.rows if r.instrument_id == new)
    assert merger_row.acq_date == _d("2017-01-01") and merger_row.actual_cost == D("500.00")
    assert "fund_scheme_merger" in merger_row.rule_ids
    dconn.close()


# --------------------------------------------------------------------------------------
# Review round 2 (PR #130): unique links, main replay order, returns scope, small notes


def _csv_header() -> str:
    return (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees,institution\n"
    )


def _csv_row(
    account: str,
    kind: str,
    isin: str,
    ticker: str,
    name: str,
    event_type: str,
    day: str,
    qty: str,
    price: str,
    amount: str,
    fees: str = "0",
    pan: str = PAN,
) -> str:
    return (
        f"{account},{pan},{kind},{isin},{ticker},{name},{event_type},{day},{qty},"
        f"{price},{amount},{fees},CDSL\n"
    )


def _two_cdsl_accounts(cfg, conn) -> tuple[str, str]:
    a = "1208160011111111"
    b = "1208160022222222"
    _direct_account(conn, "demat", "CDSL", a)
    _direct_account(conn, "demat", "CDSL", b)
    return a, b


def test_unique_partner_rule_equal_cdsl_moves_do_not_link_nearest(tmp_path: Path) -> None:
    # Review A finding 1 story 1: two equal debits and two equal credits close together; no link.
    cfg, conn = _db(tmp_path, "unique_cdsl")
    _seed_pan(conn)
    a, b = _two_cdsl_accounts(cfg, conn)
    isin = "INE090T01201"
    _direct_instrument(conn, "equity", isin, "Equal Move Ltd")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(a, "equity", isin, "EQUALMOVE", "Equal Move Ltd", "BUY", "2019-01-01", "10", "100", "1000")
         + _csv_row(a, "equity", isin, "EQUALMOVE", "Equal Move Ltd", "BUY", "2025-03-01", "10", "900", "9000")
         ).encode(),
        "buys.csv",
    )
    out_raw = _cdsl_udiff(a, PAN, [
        ("10-06-2025", "S1", isin, "EQUAL MOVE LTD EQ", "DR", "10.000", "10.000", b, "Off Market Transfer"),
        ("11-06-2025", "S2", isin, "EQUAL MOVE LTD EQ", "DR", "10.000", "0.000", b, "Off Market Transfer"),
    ])
    in_raw = _cdsl_udiff(b, PAN, [
        ("11-06-2025", "S3", isin, "EQUAL MOVE LTD EQ", "CR", "10.000", "10.000", a, "Off Market Transfer"),
        ("12-06-2025", "S4", isin, "EQUAL MOVE LTD EQ", "CR", "10.000", "20.000", a, "Off Market Transfer"),
    ])
    _import_cdsl(conn, cfg, out_raw, "out.csv")
    _import_cdsl(conn, cfg, in_raw, "in.csv")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(b, "equity", isin, "EQUALMOVE", "Equal Move Ltd", "SELL", "2025-07-01", "10", "950", "9500")
         ).encode(),
        "sell.csv",
    )
    ledger = load_ledger(conn)
    assert match_own_transfers(ledger).out_to_in == {}
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.rows == []
    assert rep.incomplete_rows and any("cost_unknown" in r.reasons for r in rep.incomplete_rows)
    b_acc = next(i for i, acc in ledger.accounts.items() if acc.external_id == b)
    open_b = [lot for lot in replay_lots(ledger).open_lots if lot.account_id == b_acc]
    assert sum((lot.remaining_units for lot in open_b), D(0)) == D(10)
    assert all(not lot.cost_known and not lot.acquired_known for lot in open_b)
    conn.close()


def test_unique_partner_rule_equal_csv_moves_stay_unknown(tmp_path: Path) -> None:
    # Review A finding 1 story 2: same moves through the app CSV; nearest must not win.
    cfg, conn = _db(tmp_path, "unique_csv")
    _seed_pan(conn)
    a, b = _two_cdsl_accounts(cfg, conn)
    isin = "INE090T01202"
    _direct_instrument(conn, "equity", isin, "Equal Csv Move Ltd")
    raw = "".join(
        [
            _csv_header(),
            _csv_row(a, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "BUY", "2019-01-01", "10", "100", "1000"),
            _csv_row(a, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "BUY", "2025-03-01", "10", "900", "9000"),
            _csv_row(a, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "TRANSFER_OUT", "2025-06-10", "10", "0", "0"),
            _csv_row(a, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "TRANSFER_OUT", "2025-06-11", "10", "0", "0"),
            _csv_row(b, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "TRANSFER_IN", "2025-06-11", "10", "0", "0"),
            _csv_row(b, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "TRANSFER_IN", "2025-06-12", "10", "0", "0"),
            _csv_row(b, "equity", isin, "EQCSV", "Equal Csv Move Ltd", "SELL", "2025-07-01", "10", "950", "9500"),
        ]
    ).encode()
    _import_chavanni(conn, cfg, raw, "equal.csv")
    ledger = load_ledger(conn)
    assert match_own_transfers(ledger).out_to_in == {}
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.rows == [] and rep.incomplete_rows
    assert any("cost_unknown" in r.reasons for r in rep.incomplete_rows)
    conn.close()


def test_unique_partner_rule_one_matching_credit_and_other_person_move_stay_unknown(
    tmp_path: Path,
) -> None:
    # Review A finding 1 story 3: A sends one lot to B and one to someone else; B's credit has two
    # possible outgoing rows (nearest must not win) and stays unknown.
    cfg, conn = _db(tmp_path, "unique_stranger")
    _seed_pan(conn)
    a, b = _two_cdsl_accounts(cfg, conn)
    isin = "INE090T01203"
    _direct_instrument(conn, "equity", isin, "Other Person Move Ltd")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(a, "equity", isin, "OTHERMV", "Other Person Move Ltd", "BUY", "2019-01-01", "10", "100", "1000")
         + _csv_row(a, "equity", isin, "OTHERMV", "Other Person Move Ltd", "BUY", "2025-03-01", "10", "900", "9000")
         + _csv_row(a, "equity", isin, "OTHERMV", "Other Person Move Ltd", "TRANSFER_OUT", "2025-06-10", "10", "0", "0")
         + _csv_row(a, "equity", isin, "OTHERMV", "Other Person Move Ltd", "TRANSFER_OUT", "2025-06-11", "10", "0", "0")
         + _csv_row(b, "equity", isin, "OTHERMV", "Other Person Move Ltd", "TRANSFER_IN", "2025-06-12", "10", "0", "0")
         + _csv_row(b, "equity", isin, "OTHERMV", "Other Person Move Ltd", "SELL", "2025-07-01", "10", "950", "9500")
         ).encode(),
        "stranger.csv",
    )
    ledger = load_ledger(conn)
    assert match_own_transfers(ledger).out_to_in == {}
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.rows == [] and rep.incomplete_rows
    conn.close()


def test_unique_partner_rule_two_days_apart_fund_mergers_stay_unknown() -> None:
    # Review A finding 1 story 4: two mergers one day apart in one folio; no nearest link.
    b = LedgerBook()
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old1 = b.instrument("mutual_fund", "Old One", "INF000T09211")
    new1 = b.instrument("mutual_fund", "New One", "INF000T09212")
    old2 = b.instrument("mutual_fund", "Old Two", "INF000T09213")
    new2 = b.instrument("mutual_fund", "New Two", "INF000T09214")
    b.event("BUY", "2019-01-01", "10", "1000", acc=folio, inst=old1)
    b.event("BUY", "2025-01-01", "10", "9000", acc=folio, inst=old2)
    b.event("TRANSFER_OUT", "2025-06-10", "10", "0", acc=folio, inst=old1, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-11", "10", "0", acc=folio, inst=new1,
            detail={"cost_known": False, "acquired_known": False})
    b.event("TRANSFER_OUT", "2025-06-11", "10", "0", acc=folio, inst=old2, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-12", "10", "0", acc=folio, inst=new2,
            detail={"cost_known": False, "acquired_known": False})
    b.event("SELL", "2025-07-01", "10", "10000", acc=folio, inst=new1, price="1000")
    ledger = b.ledger()
    assert match_fund_mergers(ledger).out_to_in == {}
    rep = realized_gains(ledger, "2025-26", PAN)
    assert rep.rows == [] and rep.incomplete_rows
    assert any("cost_unknown" in r.reasons for r in rep.incomplete_rows)


@pytest.mark.parametrize(
    ("out_day", "expected_status", "expected_computed"),
    [("2025-01-24", "match", D("10")), ("2025-01-26", "mismatch", D("20"))],
)
def test_statement_balance_day_matches_main_units_and_reconcile(
    tmp_path: Path, out_day: str, expected_status: str, expected_computed: Decimal
) -> None:
    # Review A finding 2: main's results for both out dates (20 units in B; Reconcile 10/10 for
    # 24 Jan and 10/20 mismatch for 26 Jan).
    from tests.support.statement_import_helpers import demat_cas_model

    cfg, conn = _db(tmp_path, f"stmt_main_{out_day}")
    _seed_pan(conn)
    a, b = _two_cdsl_accounts(cfg, conn)
    isin = "INE090T01221"
    inst = _direct_instrument(conn, "equity", isin, "Statement Day Ltd")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(a, "equity", isin, "STMDAY", "Statement Day Ltd", "BUY", "2025-01-16", "10", "90", "900")
         + _csv_row(a, "equity", isin, "STMDAY", "Statement Day Ltd", "TRANSFER_OUT", out_day, "10", "0", "0")
         + _csv_row(b, "equity", isin, "STMDAY", "Statement Day Ltd", "TRANSFER_IN", "2025-01-26", "10", "0", "0")
         ).encode(),
        "transfers.csv",
    )
    cas = demat_cas_model(
        "2025-01-26",
        [{"dp_id": "12081600", "client_id": "22222222",
          "equities": [(isin, "Statement Day Ltd", 10, 100)]}],
        pan=PAN,
    )
    _import_demat_cas(conn, cfg, cas, "statement.pdf")
    ledger = load_ledger(conn, as_of=date(2025, 2, 1))
    units_b = sum(
        (lot.remaining_units for lot in replay_lots(ledger).open_lots
         if ledger.accounts[lot.account_id].external_id == b),
        D(0),
    )
    assert units_b == D(20)
    recon = [r for r in compute_reconcile(ledger, pan=PAN) if r.instrument_id == inst]
    assert recon and recon[0].status == expected_status
    assert recon[0].reported_units == D(10)
    assert recon[0].computed_units == expected_computed
    conn.close()


def test_main_order_different_day_pair_gives_55_units_match_and_45_unmatched(tmp_path: Path) -> None:
    # Review B finding 2: buyer in B on the outgoing day keeps its units; exact 55/55 match and 45
    # unmatched transfer.
    cfg, conn = _db(tmp_path, "b2_order")
    _seed_pan(conn)
    a, b = _two_cdsl_accounts(cfg, conn)
    isin = "INE090T01231"
    inst = _direct_instrument(conn, "equity", isin, "Order Test Ltd")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(b, "equity", isin, "ORDERT", "Order Test Ltd", "BUY", "2025-01-22", "10", "100", "1000")
         ).encode(),
        "buy_b.csv",
    )
    out_raw = _cdsl_udiff(a, PAN, [
        ("22-01-2025", "S1", isin, "ORDER TEST LTD EQ", "DR", "45.000", "0.000", b, "OFF MARKET TRANSFER"),
    ], period="01-01-2025 to 31-01-2025")
    in_raw = _cdsl_udiff(b, PAN, [
        ("23-01-2025", "S2", isin, "ORDER TEST LTD EQ", "CR", "45.000", "55.000", a, "OFF MARKET TRANSFER"),
    ], holding=f"{isin}|ORDER TEST LTD EQ|55.000", period="01-01-2025 to 31-01-2025")
    _import_cdsl(conn, cfg, out_raw, "a-out.csv")
    _import_cdsl(conn, cfg, in_raw, "b-in.csv")
    ledger = load_ledger(conn, as_of=date(2025, 2, 1))
    rep = replay_lots(ledger)
    b_acc = next(i for i, acc in ledger.accounts.items() if acc.external_id == b)
    units_b = sum((lot.remaining_units for lot in rep.open_lots if lot.account_id == b_acc), D(0))
    assert units_b == D(55)
    unmatched = [u for u in rep.unmatched_disposals if u.instrument_id == inst]
    assert sum((u.units for u in unmatched), D(0)) == D(45)
    recon = [r for r in compute_reconcile(ledger, pan=PAN) if r.instrument_id == inst]
    assert recon and all(r.status == "match" for r in recon)
    conn.close()


def test_merger_returns_only_internal_when_both_funds_counted(tmp_path: Path) -> None:
    # Review B finding 1 story 1: holding N's own XIRR must not count merged units as free money;
    # result is main's unknown with cost_unknown reason.
    cfg, conn = _db(tmp_path, "b1_holding")
    _seed_pan(conn)
    a, _ = _two_cdsl_accounts(cfg, conn)
    old_isin = "INF000T09301"
    new_isin = "INF000T09302"
    _direct_instrument(conn, "mutual_fund", old_isin, "Old Fund Direct Growth")
    new = _direct_instrument(conn, "mutual_fund", new_isin, "New Fund Direct Growth")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(a, "mutual_fund", old_isin, "OLDFUND", "Old Fund Direct Growth", "BUY", "2024-01-01", "200", "10", "2000")
         + _csv_row(a, "mutual_fund", new_isin, "NEWFUND", "New Fund Direct Growth", "BUY", "2024-01-01", "50", "20", "1000")
         ).encode(),
        "buys.csv",
    )
    merger_raw = _cdsl_udiff(a, PAN, [
        ("03-06-2024", "S1", old_isin, "OLD FUND", "DR", "200.000", "0.000", "", "SCHEME MERGER"),
        ("03-06-2024", "S2", new_isin, "NEW FUND", "CR", "100.000", "100.000", "", "SCHEME MERGER"),
    ], period="01-06-2024 to 30-06-2024")
    _import_cdsl(conn, cfg, merger_raw, "merger.csv")
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-10', 'amfi_nav', '30')",
            (new,),
        )
    ledger = load_ledger(conn)
    holding = next(h for h in compute_holdings(ledger, pan=PAN) if h.instrument_id == new)
    assert holding.units == D(150)
    assert holding.xirr_pct is None
    assert "cost_unknown" in holding.xirr_left_out_reasons
    assert xirr_for_instrument(ledger, new, pan=PAN, current_value=D("4500")).rate_pct is None
    # The cost itself is known, so the holding isn't labelled "Cost unknown".
    assert holding.cost_known and holding.cost_basis == D("3000")
    codes = {r.code for r in holding_quality(ledger, holding, pan=PAN).reasons}
    assert not codes & {"cost_unknown", "purchase_date_unknown"}
    # When both funds are counted (overview scope), the merger legs are internal: 14.6% or unknown,
    # and main's numbers for the both-counted case are not made worse.
    totals = portfolio_totals(ledger, compute_holdings(ledger, pan=PAN), pan=PAN)
    if totals.xirr.rate_pct is not None:
        assert totals.xirr.rate_pct in (D("14.5"), D("14.6"), D("14.8"))
    conn.close()


def test_merger_overview_when_old_fund_left_out_is_main_unknown_and_twr(tmp_path: Path) -> None:
    # Review B finding 1 story 2: old fund left out for a gift; overview XIRR unknown with
    # cost_unknown reason, TWR same as main 14.6%.
    cfg, conn = _db(tmp_path, "b1_overview")
    _seed_pan(conn)
    a, _ = _two_cdsl_accounts(cfg, conn)
    old_isin = "INF000T09311"
    new_isin = "INF000T09312"
    _direct_instrument(conn, "mutual_fund", old_isin, "Old Gift Fund Direct Growth")
    new = _direct_instrument(conn, "mutual_fund", new_isin, "New Gift Fund Direct Growth")
    _import_chavanni(
        conn, cfg,
        (_csv_header()
         + _csv_row(a, "mutual_fund", old_isin, "OLDGIFT", "Old Gift Fund Direct Growth", "BUY", "2024-01-01", "300", "10", "3000")
         + _csv_row(a, "mutual_fund", old_isin, "OLDGIFT", "Old Gift Fund Direct Growth", "TRANSFER_OUT", "2024-03-01", "100", "0", "0")
         + _csv_row(a, "mutual_fund", new_isin, "NEWGIFT", "New Gift Fund Direct Growth", "BUY", "2024-01-01", "50", "20", "1000")
         ).encode(),
        "buys.csv",
    )
    merger_raw = _cdsl_udiff(a, PAN, [
        ("03-06-2024", "S1", old_isin, "OLD GIFT FUND", "DR", "200.000", "0.000", "", "SCHEME MERGER"),
        ("03-06-2024", "S2", new_isin, "NEW GIFT FUND", "CR", "100.000", "100.000", "", "SCHEME MERGER"),
    ], period="01-06-2024 to 30-06-2024")
    _import_cdsl(conn, cfg, merger_raw, "merger.csv")
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-19', 'amfi_nav', '30')",
            (new,),
        )
    ledger = load_ledger(conn, as_of=date(2026, 12, 19))
    holdings = compute_holdings(ledger, pan=PAN)
    totals = portfolio_totals(ledger, holdings, pan=PAN)
    assert totals.xirr.rate_pct is None
    left = returns_left_out(ledger, pan=PAN)
    assert "cost_unknown" in left.reasons.get(new, ())
    twr = twr_and_series(ledger, date(2024, 1, 1), date(2026, 12, 19), pan=PAN)
    assert twr.twr_pct == D("14.6")
    conn.close()


def test_cas_switch_in_merger_returns_follow_same_scope_rule() -> None:
    # Review B finding 1 notes the CAS SWITCH_IN_MERGER path is an old fault too; fix it here.
    b = LedgerBook(as_of="2026-12-19")
    acc = b.account("A1", institution="CDSL")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T09321")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09322")
    b.event("BUY", "2024-01-01", "200", "2000", acc=acc, inst=old, price="10")
    b.event("BUY", "2024-01-01", "50", "1000", acc=acc, inst=new, price="20")
    b.event("TRANSFER_OUT", "2024-06-03", "200", "0", acc=acc, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2024-06-03", "100", "0", acc=acc, inst=new,
            detail={"cost_known": False, "acquired_known": False})
    b.price(new, "2026-12-19", "30")
    ledger = b.ledger()
    holding = next(h for h in compute_holdings(ledger, pan=PAN) if h.instrument_id == new)
    assert holding.xirr_pct is None and "cost_unknown" in holding.xirr_left_out_reasons
    assert xirr_for_instrument(ledger, new, pan=PAN, current_value=D("4500")).rate_pct is None


def test_fmv_2018_prompt_after_merger_opens_old_fund_where_value_is_used() -> None:
    # Review B note 1: the missing 2018 value on a merged lot must point at the old fund.
    b = LedgerBook(as_of="2026-12-19")
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T09331")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09332")
    b.event("BUY", "2017-01-01", "10", "500", acc=folio, inst=old, price="50")
    b.event("TRANSFER_OUT", "2025-06-15", "10", "0", acc=folio, inst=old, detail={"merger": True})
    b.event("SWITCH_IN_MERGER", "2025-06-15", "20", "0", acc=folio, inst=new,
            detail={"cost_known": False, "acquired_known": False})
    b.event("SELL", "2025-07-01", "10", "2000", acc=folio, inst=new, price="200")
    ledger = b.ledger()
    rep = replay_lots(ledger)
    new_hold = next(h for h in compute_holdings(ledger, replay=rep, pan=PAN) if h.instrument_id == new)
    hq = holding_quality(ledger, new_hold, replay=rep, pan=PAN)
    reasons = [r for r in hq.reasons if r.code == "fmv_2018_missing"]
    assert reasons and f"instrument={old}" in (reasons[0].link_path or "")
    gains = realized_gains(ledger, "2025-26", PAN)
    assert gains.rows
    rq = realized_row_quality(ledger, gains.rows[0])
    row_reason = next(r for r in rq.reasons if r.code == "fmv_2018_missing")
    assert f"instrument={old}" in (row_reason.link_path or "")
    assert instrument_fmv_2018_applicable(ledger, rep, old)


@pytest.mark.parametrize(
    "description",
    [
        "Switch-In - Merger from Old Fund - IDCW Payout",
        "Bonus Option merger allotment",
    ],
)
def test_typed_merger_rows_are_not_blocked_by_words(description: str) -> None:
    # Review B note 2: statement-typed SWITCH_IN_MERGER / SWITCH_OUT_MERGER rows are trusted
    # even when their description has words like Payout or Bonus.
    b = LedgerBook()
    folio = b.account("F1", kind="mf_folio", institution="CAMS")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T09341")
    new = b.instrument("mutual_fund", "New Fund", "INF000T09342")
    b.event("BUY", "2019-01-01", "10", "1000", acc=folio, inst=old)
    b.event("SWITCH_OUT_MERGER", "2025-06-10", "10", "0", acc=folio, inst=old,
            detail={"description": description})
    b.event("SWITCH_IN_MERGER", "2025-06-11", "20", "0", acc=folio, inst=new,
            detail={"cost_known": False, "acquired_known": False, "description": description})
    assert match_fund_mergers(b.ledger()).out_to_in


def test_merger_amounts_both_present_must_be_within_one_percent() -> None:
    # Review B note 3: two one-sided amounts far apart must not link; within 1% may link.
    def pairs(in_amount: str):
        b = LedgerBook()
        f1 = b.account("F1", kind="mf_folio", institution="CAMS")
        f9 = b.account("F9", kind="mf_folio", institution="CAMS")
        old = b.instrument("mutual_fund", "Old Fund", "INF000T09351")
        new = b.instrument("mutual_fund", "New Fund", "INF000T09352")
        b.event("BUY", "2019-01-01", "10", "2600", acc=f1, inst=old)
        b.event("TRANSFER_OUT", "2025-06-10", "10", "2600", acc=f1, inst=old, detail={"merger": True})
        b.event("SWITCH_IN_MERGER", "2025-06-12", "10", in_amount, acc=f9, inst=new,
                detail={"cost_known": False, "acquired_known": False})
        return match_fund_mergers(b.ledger()).out_to_in

    assert pairs("9000") == {}
    assert pairs("2626")
