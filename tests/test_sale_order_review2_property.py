"""Property tests for the review-2 rules of issue #129 (fix148b).

Covers oversold sales, one/two demats and brokers, same/next-day moves, fund mergers, splits,
bonuses between a sale and the statement, and entered dates.  The reference run disables only
the #129 order module/reassignment, so it is the replay's unit/demand baseline.
"""

from __future__ import annotations

import copy
import os
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from chavanni.core.ledger.engine import (
    replay_checkpoints,
    replay_lots,
)
from chavanni.core.ledger.models import ZERO
from test_unknown_date_order import OPEN_UNKNOWN, Book

D = Decimal
SEEDS = int(os.environ.get("REVIEW2_PROPERTY_SEEDS", "12"))
# Seeds found by larger local runs: same-day second broker, unmatched disposal rounding, etc.
REGRESSION_SEEDS = (483, 3539, 5984, 6830, 9008, 16652, 17353, 18241, 18765)
PROPERTY_SEEDS = sorted(set(range(SEEDS)) | set(REGRESSION_SEEDS))


def _d(s: str) -> date:
    return date.fromisoformat(s)


class Scenario:
    def __init__(
        self,
        book: Book,
        *,
        opening: dict[str, Any] | None = None,
        sales: list[tuple[int, date]] | None = None,
        earliest_variant: str = "1900-01-01",
        statement_day: str = "2025-03-31",
    ):
        self.book = book
        self.opening = opening
        self.sales = sales or []
        self.earliest_variant = earliest_variant
        self.statement_day = statement_day


def _make_scenario(seed: int) -> Scenario:
    rng = random.Random(seed)
    kind = rng.choice(
        [
            "one_demat",
            "pair",
            "one_demat",
            "two_demats",
            "demat_two_brokers",
            "two_brokers",
            "fund_merger",
        ]
    )
    b = Book(as_of="2026-06-01")
    opening: dict[str, Any] | None = None
    if kind == "fund_merger":
        folio = b.account("F1", kind="mf_folio", institution="CAMS")
        old = b.instrument(kind="mutual_fund", name="Old Fund")
        new = b.instrument(kind="mutual_fund", name="New Fund")
        accounts = [folio]
    else:
        demat = b.account("D1", kind="demat", institution="CDSL") if kind in (
            "one_demat",
            "pair",
            "two_demats",
            "demat_two_brokers",
        ) else None
        broker = b.account("Z1", kind="broker", institution="Zerodha") if kind in (
            "pair",
            "demat_two_brokers",
            "two_brokers",
        ) else None
        broker2 = b.account("Z2", kind="broker", institution="Groww") if kind in (
            "demat_two_brokers",
            "two_brokers",
        ) else None
        demat2 = b.account("D2", kind="demat", institution="CDSL") if kind == "two_demats" else None
        accounts = [a for a in (demat, demat2, broker, broker2) if a is not None]
        inst = b.instrument()

    # Known buys in 2024 (before the opening statement).
    known_by_account: dict[int, Decimal] = defaultdict(lambda: ZERO)
    n_buys = rng.randint(1, 3)
    for _idx in range(n_buys):
        acc = rng.choice(accounts)
        qty = D(rng.randint(4, 20))
        price = D(rng.randint(20, 100))
        day = f"2024-{rng.randint(1, 9):02d}-{rng.randint(1, 25):02d}"
        if kind == "fund_merger":
            inst_use = old
        else:
            inst_use = inst
        b.event("BUY", day, str(qty), str(qty * price), acc=acc, inst=inst_use, price=str(price))
        known_by_account[acc] += qty

    # Statement opening balance with some undated units (except two pure brokers).
    action_day = "2025-05-05"
    statement_day = "2025-03-31"
    earliest_variant = "1900-01-01"
    if kind != "two_brokers":
        unknown_qty = D(rng.randint(3, 18))
        if kind == "fund_merger":
            open_acc = folio
            open_inst = old
            statement_balance = known_by_account[open_acc] + unknown_qty
        else:
            open_acc = demat if demat is not None else accounts[0]
            open_inst = inst
            broker_total = sum(
                (known_by_account[a] for a in (broker, broker2) if a is not None), ZERO
            )
            statement_balance = known_by_account[open_acc] + broker_total + unknown_qty
        eid = b.event(
            "OPENING_LOT",
            statement_day,
            str(statement_balance),
            str(statement_balance * D("10")),
            acc=open_acc,
            inst=open_inst,
            price="10",
            detail=OPEN_UNKNOWN,
            statement_units=str(statement_balance),
        )
        opening = {
            "event_id": eid,
            "account": open_acc,
            "instrument": open_inst,
            "added": unknown_qty,
            "statement_units": statement_balance,
        }
        # Sometimes an earlier zero statement proves an earliest date.
        if rng.random() < 0.4:
            b.snapshot(open_acc, open_inst, "2024-12-31", "0")
            earliest_variant = "2025-01-01"
        else:
            earliest_variant = "1900-01-01"

    # Optional corporate action after the opening balance.
    if kind != "fund_merger" and rng.random() < 0.6:
        if rng.random() < 0.5:
            b.action(inst, "SPLIT", action_day, rng.choice(["2", "1"]), rng.choice(["1", "2"]))
        else:
            b.action(inst, "BONUS", action_day, rng.choice(["1", "1"]), rng.choice(["1", "2"]))

    # Optional own-account move (same or next day) for two demats or demat+broker.
    move_target = None
    if kind in ("two_demats", "pair", "demat_two_brokers") and rng.random() < 0.6:
        source = demat
        dest = demat2 if demat2 is not None else broker
        if dest is not None and source != dest:
            move_qty = D(rng.randint(2, 12))
            move_day = "2025-06-10"
            shift = rng.choice([0, 1])
            in_day = (date(2025, 6, 10) + timedelta(days=shift)).isoformat()
            inst_use = inst
            b.event(
                "TRANSFER_OUT",
                move_day,
                str(move_qty),
                "0",
                acc=source,
                inst=inst_use,
                price="0",
                detail={"cost_known": False, "acquired_known": False},
            )
            b.event(
                "TRANSFER_IN",
                in_day,
                str(move_qty),
                "0",
                acc=dest,
                inst=inst_use,
                price="0",
                detail={"cost_known": False, "acquired_known": False},
            )
            move_target = dest

    if kind == "fund_merger":
        total_old = known_by_account[folio] + (opening["added"] if opening else ZERO)
        b.event(
            "TRANSFER_OUT",
            "2025-06-15",
            str(total_old),
            "0",
            acc=folio,
            inst=old,
            price="0",
            detail={"merger": True},
        )
        b.event(
            "SWITCH_IN_MERGER",
            "2025-06-15",
            str(total_old),
            "0",
            acc=folio,
            inst=new,
            price="0",
            detail={"cost_known": False, "acquired_known": False},
        )

    # Sales, sometimes oversold.  They are in the current FY 2025-26.
    sales: list[tuple[int, date]] = []
    sale_accounts = [move_target] if move_target is not None else accounts
    total_supply = (
        sum(
            (
                known_by_account[a]
                for a in accounts
                if a != (opening["account"] if opening and kind != "fund_merger" else -1)
            ),
            ZERO,
        )
        + (opening["added"] if opening else ZERO)
    )
    if opening and kind == "fund_merger":
        total_supply = known_by_account[folio] + opening["added"]
    for _idx in range(rng.randint(1, 3)):
        acc = rng.choice(sale_accounts)
        base = rng.randint(2, 12)
        if total_supply > ZERO and rng.random() < 0.35:
            oversold = rng.randint(1, 4)
            qty = total_supply + D(oversold)
        else:
            qty = min(D(base), max(D(base), total_supply)) if total_supply > ZERO else D(base)
            qty = D(base)
        qty = max(qty, D("1"))
        price = D(rng.randint(15, 120))
        day = f"2025-{rng.choice([7, 8, 9, 10, 11, 12]):02d}-{rng.randint(1, 25):02d}"
        inst_use = new if kind == "fund_merger" else inst
        event_type = "REDEMPTION" if kind == "fund_merger" else "SELL"
        eid = b.event(
            event_type,
            day,
            str(qty),
            str((qty * price).quantize(D("0.01"))),
            acc=acc,
            inst=inst_use,
            price=str(price),
        )
        sales.append((eid, _d(day)))
        total_supply = max(ZERO, total_supply - qty)
    return Scenario(
        b,
        opening=opening,
        sales=sales,
        earliest_variant=earliest_variant,
        statement_day=statement_day,
    )


def _disable_order_module(monkeypatch: pytest.MonkeyPatch) -> None:
    import chavanni.core.ledger.engine as engine

    monkeypatch.setattr(
        engine,
        "apply_sale_order",
        lambda ledger, recorder, matches, *, match_index_start: matches,
    )
    monkeypatch.setattr(engine, "_order_opening_shifts", lambda ledger, temp_adj: {})
    monkeypatch.setattr(engine, "_quick_order_candidates", lambda ledger, cutoff: False)
    monkeypatch.setattr(engine, "_needs_order_module", lambda rep, ledger: False)


def _reference_units(ledger, dates: list[date]) -> dict[str, Any]:
    rep = replay_lots(ledger)
    cps = replay_checkpoints(ledger, dates)
    return rep, cps


def _unit_series(cps: dict[tuple[int, int], list[Any]], dates: list[date]) -> dict[tuple[date, int], Decimal]:
    out: dict[tuple[date, int], Decimal] = {}
    for (_aid, iid), series in cps.items():
        for day, row in zip(dates, series, strict=True):
            out[(day, iid)] = out.get((day, iid), ZERO) + row[0]
    return out


def _sale_totals(rep) -> dict[int, Decimal]:
    out: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for m in rep.closed_matches:
        out[m.sell_event_id] += m.units
    return dict(out)


def _unmatched_totals(rep) -> list[tuple[int, Decimal, Decimal, Decimal, Decimal]]:
    return sorted(
        (
            u.event_id,
            u.units,
            u.sale_amount,
            u.sell_fees,
            u.stt,
        )
        for u in rep.unmatched_disposals
    )


@pytest.mark.parametrize("seed", PROPERTY_SEEDS)
def test_review2_units_and_demands_stay_main(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _make_scenario(seed)
    book = case.book
    ledger = book.ledger()
    dates = sorted({ev.trade_date for ev in ledger.events} | {ledger.as_of})
    full = replay_lots(ledger)
    full_cps = replay_checkpoints(ledger, dates)
    with monkeypatch.context() as m:
        _disable_order_module(m)
        ref, ref_cps = _reference_units(ledger, dates)
    assert _unit_series(full_cps, dates) == _unit_series(ref_cps, dates), seed
    assert _sale_totals(full) == _sale_totals(ref), seed
    assert _unmatched_totals(full) == _unmatched_totals(ref), seed
    full_open = sum((lot.remaining_units for lot in full.open_lots), ZERO)
    ref_open = sum((lot.remaining_units for lot in ref.open_lots), ZERO)
    assert full_open == ref_open, seed

    # Enter the missing date/cost: units/demands must still equal main.
    if case.opening is not None:
        entered = copy.deepcopy(book)
        ev = next(e for e in entered.events if e.id == case.opening["event_id"])
        from dataclasses import replace

        detail = dict(ev.detail or {})
        detail.update(
            cost_known=True,
            acquired_known=True,
            original_acq_date="2020-01-01",
            cost_entered_by_user=True,
            entered_for_units=str(case.opening["added"]),
        )
        entered.events[entered.events.index(ev)] = replace(
            ev,
            amount=case.opening["added"] * D("10"),
            detail=detail,
        )
        entered_ledger = entered.ledger()
        full2 = replay_lots(entered_ledger)
        full2_cps = replay_checkpoints(entered_ledger, dates)
        with monkeypatch.context() as m:
            _disable_order_module(m)
            ref2, ref2_cps = _reference_units(entered_ledger, dates)
        assert _unit_series(full2_cps, dates) == _unit_series(ref2_cps, dates), (seed, "entered")
        assert _sale_totals(full2) == _sale_totals(ref2), (seed, "entered")
        assert _unmatched_totals(full2) == _unmatched_totals(ref2), (seed, "entered")
        assert sum((lot.remaining_units for lot in full2.open_lots), ZERO) == sum(
            (lot.remaining_units for lot in ref2.open_lots), ZERO
        ), (seed, "entered")


@pytest.mark.parametrize("seed", PROPERTY_SEEDS)
def test_review2_later_account_purchase_does_not_change_earlier_sale(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chavanni.core.tax.gains import realized_gains
    from test_unknown_date_order import PAN

    rng = random.Random(seed + 7000)
    b = Book(as_of="2026-06-01")
    demat = b.account("D1", kind="demat", institution="CDSL")
    broker = b.account("Z1", kind="broker", institution="Zerodha")
    inst = b.instrument()
    q1 = D(rng.randint(10, 30))
    q2 = D(rng.randint(10, 30))
    total = q1 + q2
    sale_q = D(rng.randint(1, int(total)))
    p1 = D(rng.randint(10, 60))
    p2 = D(rng.randint(10, 60))
    sale_p = D(rng.randint(20, 120))
    b.event("BUY", "2023-01-10", str(q1), str(q1 * p1), acc=demat, inst=inst, price=str(p1))
    b.event("BUY", "2024-01-10", str(q2), str(q2 * p2), acc=broker, inst=inst, price=str(p2))
    sell_id = b.event(
        "SELL", "2024-06-03", str(sale_q), str(sale_q * sale_p), acc=broker, inst=inst, price=str(sale_p)
    )
    before_ledger = b.ledger()
    before_rep = replay_lots(before_ledger)
    before_rows = realized_gains(before_ledger, "2024-25", PAN, replay=before_rep)
    before_matches = sorted(
        (
            m.units,
            m.cost_amount,
            m.allocated_acq_fees,
            m.sale_amount,
            m.acq_date,
            m.cost_known,
            m.acquired_known,
            m.order_uncertain,
        )
        for m in before_rep.closed_matches
        if m.sell_event_id == sell_id
    )
    extra = b.account("Z2", kind="broker", institution="Groww") if seed % 2 == 0 else b.account(
        "D2", kind="demat", institution="CDSL"
    )
    b.event("BUY", "2026-05-04", "1", "10", acc=extra, inst=inst, price="10")
    after_ledger = b.ledger()
    after_rep = replay_lots(after_ledger)
    after_rows = realized_gains(after_ledger, "2024-25", PAN, replay=after_rep)
    after_matches = sorted(
        (
            m.units,
            m.cost_amount,
            m.allocated_acq_fees,
            m.sale_amount,
            m.acq_date,
            m.cost_known,
            m.acquired_known,
            m.order_uncertain,
        )
        for m in after_rep.closed_matches
        if m.sell_event_id == sell_id
    )
    assert after_matches == before_matches, seed
    assert [
        (r.units, r.cost_of_acquisition, r.sale_consideration, r.gain, r.term)
        for r in after_rows.rows
    ] == [
        (r.units, r.cost_of_acquisition, r.sale_consideration, r.gain, r.term)
        for r in before_rows.rows
    ], seed
    assert [
        (r.units, r.actual_cost, r.term, r.note) for r in after_rows.incomplete_rows
    ] == [
        (r.units, r.actual_cost, r.term, r.note) for r in before_rows.incomplete_rows
    ], seed


def _lot_sig(rep) -> list[tuple[Any, ...]]:
    return sorted(
        (
            lot.account_id,
            lot.acq_date,
            lot.remaining_units,
            lot.remaining_cost.quantize(D("0.01")),
        )
        for lot in rep.open_lots
        if lot.remaining_units > ZERO
    )


def _row_sig(report) -> list[tuple[Any, ...]]:
    return sorted(
        (r.units, r.actual_cost, r.gain, r.term) for r in report.rows
    )


@pytest.mark.parametrize("seed", PROPERTY_SEEDS)
def test_review2_entered_date_true_lots_one_account(seed: int) -> None:
    from chavanni.core.tax.gains import realized_gains
    from test_unknown_date_order import PAN

    rng = random.Random(seed + 9000)
    H = D(rng.randint(3, 15))
    ph = D(rng.randint(5, 60))
    K = D(rng.randint(4, 20))
    pk = D(rng.randint(5, 60))
    S = D(rng.randint(1, int(H + K)))
    split = rng.choice([None, ("2", "1"), ("1", "2")])
    hidden_day = "2020-01-01"
    sale_day = "2025-04-10"
    statement_day = "2025-06-30"

    # True history: the hidden purchase exists from 2020.
    tb = Book(as_of="2026-06-01")
    tacc = tb.account("D1", kind="demat", institution="CDSL")
    tinst = tb.instrument()
    tb.event("BUY", hidden_day, str(H), str(H * ph), acc=tacc, inst=tinst, price=str(ph))
    tb.event("BUY", "2024-01-10", str(K), str(K * pk), acc=tacc, inst=tinst, price=str(pk))
    tb.event("SELL", sale_day, str(S), str(S * D("25")), acc=tacc, inst=tinst, price="25")
    if split is not None:
        tb.action(tinst, "SPLIT", "2025-05-05", split[0], split[1])
    true_ledger = tb.ledger()
    true_rep = replay_lots(true_ledger)

    factor = D("1")
    if split is not None:
        factor = D(split[0]) / D(split[1])
    # Main recorded own units after the sale (the app did not know the hidden buy).
    recorded_own_pre = K - min(K, S)
    statement_balance = (H + K - S) * factor
    own_after_split = recorded_own_pre * factor
    app_added_post = statement_balance - own_after_split
    pre_added = app_added_post / factor
    app = Book(as_of="2026-06-01")
    acc = app.account("D1", kind="demat", institution="CDSL")
    inst = app.instrument()
    app.event("BUY", "2024-01-10", str(K), str(K * pk), acc=acc, inst=inst, price=str(pk))
    app.event(
        "SELL", sale_day, str(S), str(S * D("25")), acc=acc, inst=inst, price="25"
    )
    if split is not None:
        app.action(inst, "SPLIT", "2025-05-05", split[0], split[1])
    app.event(
        "OPENING_LOT",
        statement_day,
        str(statement_balance),
        str(pre_added * ph),
        acc=acc,
        inst=inst,
        price="10",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": hidden_day,
            "cost_entered_by_user": True,
            "entered_for_units": str(app_added_post),
        },
        statement_units=str(statement_balance),
    )
    app_ledger = app.ledger()
    app_rep = replay_lots(app_ledger)
    assert _lot_sig(app_rep) == _lot_sig(true_rep), (seed, H, K, S, split, _lot_sig(app_rep), _lot_sig(true_rep))
    if S <= K:
        app_report = realized_gains(app_ledger, "2025-26", PAN, replay=app_rep)
        true_report = realized_gains(true_ledger, "2025-26", PAN, replay=true_rep)
        assert _row_sig(app_report) == _row_sig(true_report), (seed, _row_sig(app_report), _row_sig(true_report))


@pytest.mark.parametrize("seed", PROPERTY_SEEDS)
def test_review2_bonus_between_sale_and_statement_property(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed + 11000)
    K = D(rng.randint(6, 25))
    S = D(rng.randint(1, int(K)))
    extra = D(rng.randint(3, 20))
    b = Book(as_of="2026-06-01")
    broker = b.account("Z1", kind="broker", institution="Zerodha")
    demat = b.account("D1", kind="demat", institution="CDSL")
    inst = b.instrument()
    b.event("BUY", "2025-01-10", str(K), str(K * D("10")), acc=broker, inst=inst, price="10")
    b.event("SELL", "2025-04-10", str(S), str(S * D("25")), acc=broker, inst=inst, price="25")
    b.action(inst, "BONUS", "2025-05-01", "1", "1")
    own_after_bonus = (K - S) * D("2")
    statement_balance = own_after_bonus + extra
    b.event(
        "OPENING_LOT",
        "2025-05-31",
        str(statement_balance),
        str(extra * D("10")),
        acc=demat,
        inst=inst,
        price="10",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2020-01-01",
            "cost_entered_by_user": True,
            "entered_for_units": str(extra),
        },
        statement_units=str(statement_balance),
    )
    ledger = b.ledger()
    full = replay_lots(ledger)
    with monkeypatch.context() as m:
        _disable_order_module(m)
        ref = replay_lots(ledger)
    assert sum((lot.remaining_units for lot in full.open_lots), ZERO) == sum(
        (lot.remaining_units for lot in ref.open_lots), ZERO
    )
    assert _sale_totals(full) == _sale_totals(ref)
    sale_matches = [m for m in full.closed_matches if m.sell_event_type == "SELL"]
    assert sale_matches and all(not m.acquired_known for m in sale_matches)
    assert all(
        "a bonus came between this sale and the statement" in (m.quality_note or "").lower()
        for m in sale_matches
    )


def _known_signature(rep, *, only_known: bool) -> dict[tuple[Any, ...], Decimal]:
    out: dict[tuple[Any, ...], Decimal] = defaultdict(lambda: ZERO)
    for m in rep.closed_matches:
        if only_known and not m.acquired_known:
            continue
        if m.units <= ZERO:
            continue
        # Bonus stripping can change bonus-unit cost with the order; it is not an order fact.
        unit_cost = (
            D("0")
            if m.lot_event_type == "BONUS"
            else (m.cost_amount / m.units).quantize(D("0.000001"))
        )
        sig = (m.sell_event_id, m.acq_date, unit_cost, m.lot_account_id)
        out[sig] += m.units
    return out


@pytest.mark.parametrize("seed", PROPERTY_SEEDS)
def test_review2_no_false_known_property(seed: int) -> None:
    from dataclasses import replace

    case = _make_scenario(seed)
    if case.opening is None:
        return
    app_rep = replay_lots(case.book.ledger())
    known_sig = _known_signature(app_rep, only_known=True)
    if not known_sig:
        return
    for old_date in (case.earliest_variant, case.statement_day):
        variant = copy.deepcopy(case.book)
        idx = next(i for i, e in enumerate(variant.events) if e.id == case.opening["event_id"])
        ev = variant.events[idx]
        detail = dict(ev.detail or {})
        detail.update(
            cost_known=True,
            acquired_known=True,
            original_acq_date=old_date,
            cost_entered_by_user=True,
            entered_for_units=str(case.opening["added"]),
        )
        variant.events[idx] = replace(ev, detail=detail)
        var_rep = replay_lots(variant.ledger())
        var_sig = _known_signature(var_rep, only_known=False)
        for sig, units in known_sig.items():
            assert var_sig.get(sig, ZERO) + D("0.000001") >= units, (
                seed,
                old_date,
                sig,
                units,
                var_sig.get(sig, ZERO),
            )
