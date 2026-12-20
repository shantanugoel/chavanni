"""Carrying cost/date facts across moves must not change units, matches or Reconcile (issue #24)."""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from chavanni.core.ledger.engine import (
    compute_reconcile,
    replay_checkpoints,
    replay_lots,
)
from chavanni.core.ledger.models import (
    Account,
    CorporateAction,
    Instrument,
    Ledger,
    LedgerEvent,
    PanInfo,
    SchemeClassRow,
    StatementSnapshot,
)
from chavanni.core.ledger.moves import move_matches

PAN = "QQQQQ1111Q"
D = Decimal


def _d(text: str) -> date:
    return date.fromisoformat(text)


class _Book:
    def __init__(self) -> None:
        self.as_of = _d("2026-06-30")
        self.pans = {PAN: PanInfo(pan=PAN, label="Test Person", is_primary=True, pan_id="p1")}
        self.accounts: dict[int, Account] = {}
        self.instruments: dict[int, Instrument] = {}
        self.events: list[LedgerEvent] = []
        self.corporate_actions: dict[int, list[CorporateAction]] = defaultdict(list)
        self.scheme_classes: dict[int, list[SchemeClassRow]] = defaultdict(list)
        self.snapshots: list[StatementSnapshot] = []
        self._next_acc = 1
        self._next_inst = 1
        self._next_ev = 1
        self._next_ca = 1
        self._next_snap = 1

    def account(self, ext: str, kind: str = "demat", institution: str = "CDSL") -> int:
        aid = self._next_acc
        self._next_acc += 1
        self.accounts[aid] = Account(
            id=aid,
            kind=kind,
            institution=institution,
            external_id=ext,
            owner_pan=PAN,
            holding_pattern="single",
            owner_confirmed_at=None,
            status="active",
            superseded_by=None,
        )
        return aid

    def instrument(self, kind: str, name: str, isin: str) -> int:
        iid = self._next_inst
        self._next_inst += 1
        self.instruments[iid] = Instrument(
            id=iid,
            kind=kind,
            isin=isin,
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
        when: date,
        qty: str,
        amount: str,
        acc: int,
        inst: int,
        *,
        fees: str = "0",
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
                trade_date=when,
                settle_date=None,
                quantity=D(qty),
                price=D("0"),
                amount=D(amount),
                fees=D(fees),
                currency="INR",
                related_event_id=None,
                source_kind=source,
                import_file_id=None,
                dedup_key=f"i{eid}",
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
        ex: date,
        num: str,
        den: str,
        *,
        allotment: date | None = None,
    ) -> None:
        cid = self._next_ca
        self._next_ca += 1
        self.corporate_actions[inst].append(
            CorporateAction(
                id=cid,
                instrument_id=inst,
                action_kind=kind,
                ex_date=ex,
                record_date=ex,
                ratio_num=D(num),
                ratio_den=D(den),
                detail={},
                source="manual",
                allotment_date=allotment,
            )
        )

    def snapshot(self, acc: int, inst: int, as_of: date, units: str) -> None:
        sid = self._next_snap
        self._next_snap += 1
        self.snapshots.append(
            StatementSnapshot(
                id=sid,
                import_file_id=1,
                account_id=acc,
                instrument_id=inst,
                as_of=as_of,
                reported_units=D(units),
                reported_value=None,
                source_kind="cas_cdsl",
            )
        )

    def ledger(self) -> Ledger:
        return Ledger(
            as_of=self.as_of,
            pans=dict(self.pans),
            accounts=dict(self.accounts),
            instruments=dict(self.instruments),
            events=list(self.events),
            corporate_actions=dict(self.corporate_actions),
            prices_by_inst={},
            scheme_classes=dict(self.scheme_classes),
            nav_2018={},
            snapshots=list(self.snapshots),
            mf_holdings={},
            import_latest_dates={},
            memo={},
        )


def _random_ledger(seed: int) -> tuple[Ledger, Decimal]:
    rng = random.Random(seed)
    b = _Book()
    broker = b.account("ZB001", kind="broker", institution="Zerodha")
    demats = [b.account(f"D{i}", kind="demat", institution="CDSL") for i in range(1, 4)]
    folios = [b.account(f"F{i}", kind="mf_folio", institution="Mutual Fund") for i in range(1, 3)]
    eq = b.instrument("equity", "Random Equity Ltd", "INE110T01111")
    old = b.instrument("mutual_fund", "Old Fund", "INF000T11111")
    new = b.instrument("mutual_fund", "New Fund", "INF000T22222")

    paid = Decimal("0")

    def buy(acc: int, inst: int, when: date, qty: int, rate: int) -> None:
        nonlocal paid
        fees = rng.choice([0, 5, 10, 25])
        amount = Decimal(qty * rate)
        paid += amount + fees
        b.event(
            "BUY",
            when,
            str(qty),
            str(amount),
            acc,
            inst,
            fees=str(fees),
        )

    # Purchases: some through the broker (pooled with the demats) and some in the demats and folios.
    for _i in range(rng.randint(1, 3)):
        when = date(2020, 1, 1) + timedelta(days=rng.randint(0, 900))
        qty = rng.choice([20, 40, 50, 100])
        rate = rng.choice([50, 100, 150])
        target = rng.choice([broker, *demats[:2]])
        buy(target, eq, when, qty, rate)
    for _i in range(rng.randint(1, 3)):
        when = date(2020, 1, 1) + timedelta(days=rng.randint(0, 900))
        qty = rng.choice([20, 50, 100])
        rate = rng.choice([10, 20, 25])
        buy(rng.choice(folios), old, when, qty, rate)
    buy(rng.choice(demats), eq, date(2023, 5, 10) + timedelta(days=rng.randint(0, 200)), 60, 120)
    buy(rng.choice(folios), old, date(2023, 8, 10) + timedelta(days=rng.randint(0, 200)), 40, 30)

    # Corporate actions: an optional split and bonus on the equity, and a bonus on the old fund.
    if rng.random() < 0.7:
        b.action(eq, "SPLIT", date(2024, 3, 1) + timedelta(days=rng.randint(0, 60)), rng.choice(["2", "3"]), "1")
    if rng.random() < 0.6:
        b.action(eq, "BONUS", date(2024, 9, 10) + timedelta(days=rng.randint(0, 60)), "1", "1")
    if rng.random() < 0.5:
        b.action(old, "BONUS", date(2024, 7, 10) + timedelta(days=rng.randint(0, 60)), "1", "2")

    # Own-account transfers: some proper pairs, some one-sided / mismatched / market / split-between.
    for _i in range(rng.randint(1, 4)):
        src, dst = rng.sample(demats, 2)
        out_day = date(2024, 1, 10) + timedelta(days=rng.randint(0, 500))
        in_day = out_day + timedelta(days=rng.randint(0, 3))
        qty = rng.choice([10, 20, 50, 100])
        source = rng.choice([eq, eq, old]) if rng.random() < 0.8 else eq
        if rng.random() < 0.15:
            in_day = out_day - timedelta(days=rng.randint(1, 2))
        in_qty = qty if rng.random() < 0.9 else qty + 10
        detail_out: dict = {}
        detail_in: dict = {}
        if rng.random() < 0.5:
            detail_out = {
                "cdsl_depository_txn": True,
                "description": "Off Market Transfer",
                "narration": "Off Market Transfer",
                "counter_bo_id": b.accounts[dst].external_id if rng.random() < 0.85 else "9999999999999999",
            }
            detail_in = {
                "cdsl_depository_txn": True,
                "description": "Off Market Transfer",
                "narration": "Off Market Transfer",
                "counter_bo_id": b.accounts[src].external_id if rng.random() < 0.85 else "8888888888888888",
                "cost_known": False,
                "acquired_known": False,
            }
        if rng.random() < 0.15:
            detail_out["narration"] = "Market Sale"
            detail_out["description"] = "Market Sale"
        b.event("TRANSFER_OUT", out_day, str(qty), "0", src, source, detail=detail_out)
        b.event("TRANSFER_IN", in_day, str(in_qty), "0", dst, source, detail=detail_in)

    # A folio move too (same fund, two folios) sometimes.
    if rng.random() < 0.6:
        out_day = date(2024, 6, 1) + timedelta(days=rng.randint(0, 300))
        b.event("TRANSFER_OUT", out_day, "10", "0", folios[0], old)
        b.event("TRANSFER_IN", out_day, "10", "0", folios[1], old)

    # Fund merger: old scheme out, new scheme in at a random ratio; sometimes on the same day,
    # sometimes a day or two apart. Occasionally only one side or an unrelated credit exists.
    merger_day = date(2025, 2, 10) + timedelta(days=rng.randint(0, 120))
    ratio_num = rng.choice([1, 2, 3])
    merger_in_day = merger_day + timedelta(days=rng.randint(0, 2))
    if rng.random() < 0.85:
        out_detail = {"merger": True} if rng.random() < 0.5 else {}
        out_type = "TRANSFER_OUT" if out_detail else "SWITCH_OUT_MERGER"
        if rng.random() < 0.5:
            out_detail = {
                "cdsl_depository_txn": True,
                "description": "Scheme Merger",
                "narration": "Scheme Merger",
            }
            out_type = "TRANSFER_OUT"
        b.event(out_type, merger_day, "25", "0", folios[0], old, detail=out_detail)
        in_detail = {"cost_known": False, "acquired_known": False}
        if rng.random() < 0.5:
            in_detail.update(
                cdsl_depository_txn=True,
                description="Amalgamation Credit",
                narration="Amalgamation Credit",
            )
            in_type = "TRANSFER_IN"
        else:
            in_type = "SWITCH_IN_MERGER"
        if rng.random() < 0.9:
            b.event(in_type, merger_in_day, str(25 * ratio_num), "0", folios[0], new, detail=in_detail)

    # Statement balances (unknown cost) and snapshots for Reconcile.
    for aid in (*demats[:2], *folios):
        if rng.random() < 0.5:
            snap_day = date(2025, 5, 1) + timedelta(days=rng.randint(0, 200))
            q = rng.choice([0, 20, 50, 100])
            b.event(
                "OPENING_LOT",
                snap_day,
                str(q),
                str(q * 100),
                aid,
                eq if aid in demats else old,
                detail={
                    "opening_balance_only": True,
                    "demat_opening_balance": aid in demats,
                    "summary_cas": aid in folios,
                    "cost_known": False,
                    "acquired_known": False,
                },
                statement_units=str(q),
            )
        snap_day = date(2025, 9, 1) + timedelta(days=rng.randint(0, 100))
        b.snapshot(aid, eq if aid in demats else old, snap_day, str(rng.choice([0, 20, 50, 100])))

    # Sales: broker and demats, some on the same day as a move, some between the two move dates,
    # and a sale in the new fund after the merger.
    for _i in range(rng.randint(1, 4)):
        target = rng.choice([broker, *demats, *folios])
        inst = eq if target in (broker, *demats) else (new if rng.random() < 0.6 else old)
        when = date(2024, 2, 1) + timedelta(days=rng.randint(0, 650))
        qty = rng.choice([10, 20, 50, 100])
        b.event("SELL", when, str(qty), str(qty * rng.choice([100, 150, 200])), target, inst)
    if rng.random() < 0.7:
        b.event(
            "SELL",
            date(2025, 6, 1) + timedelta(days=rng.randint(0, 30)),
            str(10 * ratio_num),
            str(10 * ratio_num * 40),
            folios[0],
            new,
        )

    # Shuffle insertion order in some seeds so matching cannot depend on event ids or file order.
    if seed % 2 == 0:
        rng.shuffle(b.events)
    return b.ledger(), paid


def _units_by_key(ledger: Ledger, dates: list[date], carry: bool):
    led = replace(ledger, memo={})
    cps = replay_checkpoints(led, dates, carry_moves=carry)
    rep = replay_lots(led, led.as_of, carry_moves=carry)
    recon = compute_reconcile(led, carry_moves=carry)
    units = {
        key: tuple(series[i][0] for i in range(len(dates)))
        for key, series in cps.items()
    }
    closed: dict[tuple[object, ...], Decimal] = defaultdict(Decimal)
    for m in rep.closed_matches:
        closed[
            (
                m.sell_event_id,
                m.sell_event_type,
                m.account_id,
                m.instrument_id,
                m.sale_price_known,
            )
        ] += m.units
    unmatched = tuple(
        sorted(
            (
                u.event_id,
                u.account_id,
                u.instrument_id,
                u.date,
                u.event_type,
                u.units,
                u.taxable,
                u.sale_price_known,
            )
            for u in rep.unmatched_disposals
        )
    )
    return units, dict(closed), unmatched, recon, rep


def _known_paid_cost(rep) -> Decimal:
    total = Decimal("0")
    for lot in rep.open_lots:
        if lot.cost_known:
            total += lot.paid_remaining_cost + lot.remaining_fees
    for m in rep.closed_matches:
        if m.sell_event_type in ("TRANSFER_OUT", "SWITCH_OUT_MERGER"):
            continue
        if m.cost_known:
            total += m.cost_amount - m.bonus_stripping_adjustment + m.allocated_acq_fees
    return total


def _has_same_day_pair(ledger: Ledger) -> bool:
    moves = move_matches(ledger)
    by_id = {ev.id: ev for ev in ledger.events}
    return any(
        by_id[out_id].trade_date == by_id[in_id].trade_date
        for out_id, in_id in moves.out_to_in.items()
        if out_id in by_id and in_id in by_id
    )


@pytest.mark.parametrize("seed", range(1, 301))
def test_carrying_facts_never_changes_units_matches_unmatched_or_reconcile(seed: int) -> None:
    ledger, paid = _random_ledger(seed)
    dates = sorted(
        {ev.trade_date for ev in ledger.events}
        | {ca.ex_date for actions in ledger.corporate_actions.values() for ca in actions}
        | {ledger.as_of}
    )
    on = _units_by_key(ledger, dates, True)
    off = _units_by_key(ledger, dates, False)
    if not _has_same_day_pair(ledger):
        # carry_moves=False is main: without a same-day pair everything must match main.
        assert on[0] == off[0], f"units changed at seed {seed}"
        assert on[1] == off[1], f"closed-match units changed at seed {seed}"
        assert on[2] == off[2], f"unmatched disposals changed at seed {seed}"
        assert on[3] == off[3], f"Reconcile changed at seed {seed}"
    else:
        # With a same-day pair, units may differ, but the person's total units must never be
        # lower than main's at any date.
        for idx in range(len(dates)):
            on_total = sum((series[idx] for series in on[0].values()), D(0))
            off_total = sum((series[idx] for series in off[0].values()), D(0))
            assert on_total >= off_total, f"units lower than main at seed {seed} date {dates[idx]}"
    paid_q = paid.quantize(Decimal("0.01"))
    known_q = _known_paid_cost(on[4]).quantize(Decimal("0.01"))
    assert known_q <= paid_q, f"known cost exceeds paid at seed {seed}"
