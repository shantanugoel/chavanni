"""Random comparison of the app with a small independent model of bonus stripping (issue #62).

The model is written from the law's text in docs/tax-rules.md#bonus-stripping, not from the app's
code: buy within three months before the record date, get a bonus, sell the original within nine
months after the record date while still holding bonus units, ignore the loss and add it to the
bonus units still held in proportion to their number. All names, PANs and prices are made up.
"""

from __future__ import annotations

import calendar
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ca_world import PAN_A, World
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.tax.gains import realized_gains

D = Decimal
PAISE = D("0.01")


def _add_months(d: date, months: int) -> date:
    total = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last))


def _q2(v: Decimal) -> Decimal:
    return v.quantize(PAISE)


def _action(w: World, inst: int, *, ex: str, num: int, den: int) -> None:
    with write_tx(w.conn):
        w.conn.execute(
            """
            INSERT INTO corporate_actions (
                instrument_id, action_kind, ex_date, record_date, ratio_num, ratio_den,
                source, created_at
            ) VALUES (?, 'BONUS', ?, ?, ?, ?, 'manual', '2026-01-01')
            """,
            (inst, ex, ex, str(num), str(den)),
        )


@dataclass
class _Lot:
    acq_date: date
    units: Decimal
    cost: Decimal
    event_type: str
    action_id: int | None = None


@dataclass(frozen=True)
class _Action:
    id: int
    date: date
    num: int
    den: int


@dataclass
class _ModelRow:
    sell_date: date
    units: Decimal
    cost: Decimal
    sale: Decimal
    gain: Decimal
    ignored: Decimal


def _model(
    buys: list[tuple[date, str, str]],
    actions_spec: list[tuple[date, int, int]],
    sells: list[tuple[date, str, str]],
) -> tuple[list[_Lot], list[_ModelRow]]:
    lots: list[_Lot] = []
    for day, qty, amount in buys:
        lots.append(_Lot(day, D(qty), D(amount), "BUY"))
    actions: list[_Action] = []
    bonus_lots: dict[int, _Lot] = {}
    for idx, (day, num, den) in enumerate(actions_spec, start=1):
        act = _Action(idx, day, num, den)
        actions.append(act)
        held = sum((lot.units for lot in lots if lot.acq_date < day), D(0))
        bonus_units = (held * D(num) / D(den)).to_integral_value(rounding="ROUND_FLOOR")
        if bonus_units > 0:
            lot = _Lot(day, D(bonus_units), D(0), "BONUS", idx)
            lots.append(lot)
            bonus_lots[idx] = lot

    rows: list[_ModelRow] = []
    for day, qty_s, amount_s in sells:
        qty_left = D(qty_s)
        total_qty = qty_left
        total_amount = D(amount_s)
        amount_rem = total_amount
        while qty_left > 0:
            active = [lot for lot in lots if lot.units > 0]
            if not active:
                raise AssertionError("random model ran out of units; generator bug")
            lot = active[0]
            take = min(qty_left, lot.units)
            cost_slice = lot.cost * take / lot.units
            if take == qty_left:
                sale_slice = amount_rem
            else:
                sale_slice = total_amount * take / total_qty
                amount_rem -= sale_slice
            lot.units -= take
            lot.cost -= cost_slice
            sale_q = _q2(sale_slice)
            cost_q = _q2(cost_slice)
            gain_pre = sale_q - cost_q
            ignored = D(0)
            gain = gain_pre
            if gain_pre < 0:
                loss = -gain_pre
                for act in actions:
                    # Law: bought within 3 months before the record date, sold within 9 months
                    # after it, while still holding bonus units allotted under that action.
                    start = _add_months(act.date, -3)
                    end = _add_months(act.date, 9)
                    bought_in_window = start <= lot.acq_date < act.date
                    sold_in_window = act.date < day <= end
                    bonus_lot = bonus_lots.get(act.id)
                    # Bonus lot was reduced above if this very slice was a bonus unit sale.
                    held = bonus_lot is not None and bonus_lot.units > 0
                    if bought_in_window and sold_in_window and held:
                        ignored = loss
                        gain = D(0)
                        # One account -> one bonus lot per action; the ignored loss is its cost.
                        bonus_lot.cost += loss
                        break
            rows.append(
                _ModelRow(
                    sell_date=day,
                    units=take,
                    cost=cost_q,
                    sale=sale_q,
                    gain=gain,
                    ignored=ignored,
                )
            )
            qty_left -= take
    return [lot for lot in lots if lot.units > 0], rows


def _dates(rng: random.Random, start: date, end: date, count: int) -> list[date]:
    span = (end - start).days
    days = sorted(rng.sample(range(span + 1), count))
    return [start + timedelta(days=d) for d in days]


@pytest.mark.parametrize("seed", range(20))
def test_random_cases_match_the_independent_law_model(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    sub = tmp_path / f"s{seed}"
    sub.mkdir()
    world = World(sub)
    try:
        inst = world.instrument()
        buys_spec: list[tuple[date, str, str]] = []
        total_bought = D(0)
        for day in _dates(rng, date(2025, 1, 1), date(2025, 5, 28), rng.randint(1, 3)):
            qty = rng.randint(20, 80)
            price = rng.randint(50, 500)
            amount = qty * price
            buys_spec.append((day, str(qty), str(amount)))
            world.buy(world.acc_a, inst, day.isoformat(), str(qty), str(amount))
            total_bought += D(qty)

        actions_spec: list[tuple[date, int, int]] = []
        if rng.random() < 0.55:
            days = _dates(rng, date(2025, 6, 1), date(2025, 8, 30), 2)
        else:
            days = _dates(rng, date(2025, 6, 1), date(2025, 8, 30), 1)
        for day in days:
            num, den = 1, rng.choice([1, 2])
            actions_spec.append((day, num, den))
            _action(world, inst, ex=day.isoformat(), num=num, den=den)

        # Compute how many units exist after the bonuses so sales never exceed holdings.
        units = total_bought
        for _day, num, den in actions_spec:
            units += (units * D(num) / D(den)).to_integral_value(rounding="ROUND_FLOOR")
        max_sell = int(units)
        num_sells = rng.randint(1, 3)
        sell_qty_total = rng.randint(0, max_sell)
        cuts = sorted(rng.randint(0, sell_qty_total) for _ in range(num_sells - 1))
        bounds = [0, *cuts, sell_qty_total]
        quantities = [bounds[i + 1] - bounds[i] for i in range(num_sells)]
        sell_dates = _dates(rng, date(2025, 9, 1), date(2026, 3, 25), num_sells)
        sells_spec: list[tuple[date, str, str]] = []
        for day, qty in zip(sell_dates, quantities, strict=False):
            if qty <= 0:
                continue
            price = rng.randint(10, 800)
            amount = qty * price
            sells_spec.append((day, str(qty), str(amount)))
            world.sell(world.acc_a, inst, day.isoformat(), str(qty), str(amount))
        if not sells_spec:
            # Keep one valid sale so every seed exercises a realisation.
            day = sell_dates[-1]
            qty = min(10, max_sell)
            if qty > 0:
                amount = qty * rng.randint(10, 800)
                sells_spec.append((day, str(qty), str(amount)))
                world.sell(world.acc_a, inst, day.isoformat(), str(qty), str(amount))

        model_lots, model_rows = _model(buys_spec, actions_spec, sells_spec)
        ledger = load_ledger(world.conn, as_of=date(2026, 3, 31))
        rep = replay_lots(ledger)
        app_lots = [lot for lot in rep.open_lots if lot.instrument_id == inst and lot.remaining_units > 0]
        model_open = sorted(
            ((lot.acq_date, lot.units, lot.cost, lot.event_type) for lot in model_lots),
        )
        app_open = sorted(
            ((lot.acq_date, lot.remaining_units, lot.remaining_cost, lot.event_type) for lot in app_lots),
        )
        assert len(app_open) == len(model_open), (seed, app_open, model_open)
        for a, m in zip(app_open, model_open, strict=False):
            assert a[0] == m[0] and a[3] == m[3], (seed, a, m)
            assert a[1] == m[1], (seed, a, m)
            assert abs(a[2] - m[2]) <= D("0.05"), (seed, a, m)

        gains = realized_gains(ledger, "2025-26", PAN_A)
        by_day: dict[date, dict[str, Decimal]] = {}
        for row in gains.rows:
            bucket = by_day.setdefault(row.sell_date, {"units": D(0), "cost": D(0), "sale": D(0), "gain": D(0), "ignored": D(0)})
            bucket["units"] += row.units
            bucket["cost"] += row.actual_cost
            bucket["sale"] += row.sale_consideration
            bucket["gain"] += row.gain
            bucket["ignored"] += row.bonus_stripping_loss_ignored
        model_by_day: dict[date, dict[str, Decimal]] = {}
        for row in model_rows:
            bucket = model_by_day.setdefault(row.sell_date, {"units": D(0), "cost": D(0), "sale": D(0), "gain": D(0), "ignored": D(0)})
            bucket["units"] += row.units
            bucket["cost"] += row.cost
            bucket["sale"] += row.sale
            bucket["gain"] += row.gain
            bucket["ignored"] += row.ignored
        assert set(by_day) == set(model_by_day), (seed, by_day, model_by_day)
        for day in by_day:
            a, m = by_day[day], model_by_day[day]
            assert a["units"] == m["units"], (seed, day, a, m)
            assert a["sale"] == m["sale"], (seed, day, a, m)
            assert abs(a["cost"] - m["cost"]) <= D("0.05"), (seed, day, a, m)
            assert abs(a["gain"] - m["gain"]) <= D("0.05"), (seed, day, a, m)
            assert abs(a["ignored"] - m["ignored"]) <= D("0.05"), (seed, day, a, m)
    finally:
        world.conn.close()
