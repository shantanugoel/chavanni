"""Random comparison of the app with a small independent model of bonus stripping (issue #62).

The model follows the law and the decisions in docs/tax-rules.md#bonus-stripping, not the app's
code: all sales of a day are applied first; "still held" means held at the end of the day; ignored
losses are added to the bonus units still held then (open lots and due-but-not-allotted units).
The generated ledgers include demergers, transfers, allotment gaps and same-day sales of original
and bonus units. A second test compares every entry order of the same-day sales. All names, PANs
and prices are made up.
"""

from __future__ import annotations

import calendar
import itertools
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

import pytest

from ca_world import PAN_A, World
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.tax.gains import realized_gains

D = Decimal
PAISE = D("0.01")


def _q2(v: Decimal) -> Decimal:
    return v.quantize(PAISE)


def _add_months(d: date, months: int) -> date:
    total = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last))


def _dates(rng: random.Random, start: date, end: date, count: int) -> list[date]:
    span = (end - start).days
    return [start + timedelta(days=x) for x in sorted(rng.sample(range(span + 1), count))]


@dataclass
class Action:
    id: int
    date: date
    allotment: date


@dataclass
class Demerger:
    date: date
    pct: Decimal


@dataclass
class Buy:
    account: int
    day: date
    qty: Decimal
    amount: Decimal


@dataclass
class Sell:
    account: int
    day: date
    qty: Decimal
    amount: Decimal


@dataclass
class TransferOut:
    account: int
    day: date
    qty: Decimal
    amount: Decimal


@dataclass
class TransferIn:
    account: int
    day: date
    qty: Decimal
    amount: Decimal
    acq_date: date


@dataclass
class Scenario:
    accounts: list[int]
    buys: list[Buy]
    action: Action
    demerger: Demerger | None
    transfers_out: list[TransferOut]
    transfers_in: list[TransferIn]
    sells: list[Sell]


@dataclass
class _Lot:
    account: int
    acq_date: date
    units: Decimal
    cost: Decimal
    event_type: str
    action_id: int | None = None
    seq: int = 0


@dataclass
class _Pending:
    action_id: int
    account: int
    units: Decimal
    credited_on: date
    adjustment: Decimal = D(0)


@dataclass
class _Row:
    sell_date: date
    account: int
    acq_date: date
    units: Decimal
    cost: Decimal
    sale: Decimal
    gain: Decimal
    ignored: Decimal = D(0)
    unallocated: Decimal = D(0)


@dataclass
class _Tracker:
    left_units: dict[int, Decimal] = field(default_factory=dict)


@dataclass
class ModelResult:
    lots: list[tuple[int, date, Decimal, Decimal, str]]
    rows: list[_Row]


def _model(s: Scenario) -> ModelResult:
    lots: list[_Lot] = []
    pending: list[_Pending] = []
    rows: list[_Row] = []
    tracker = _Tracker()
    seq = 0
    all_events: list[tuple[date, int, str, object]] = []
    for b in s.buys:
        all_events.append((b.day, 1, "buy", b))
    for t in s.transfers_in:
        all_events.append((t.day, 1, "tin", t))
    for t in s.transfers_out:
        all_events.append((t.day, 2, "tout", t))
    for x in s.sells:
        all_events.append((x.day, 2, "sell", x))

    action = s.action
    action_dates = {action.date, action.allotment}
    dem_dates = {s.demerger.date} if s.demerger else set()
    dates = sorted({e[0] for e in all_events} | action_dates | dem_dates)

    def active_lots(account: int | None = None) -> list[_Lot]:
        out = [
            lot
            for lot in lots
            if lot.units > 0 and (account is None or lot.account == account)
        ]
        out.sort(key=lambda lot: (lot.acq_date, lot.seq))
        return out

    def held_units(action_id: int) -> Decimal:
        lot_units = sum(
            (lot.units for lot in lots if lot.units > 0 and lot.action_id == action_id),
            D(0),
        )
        pend_units = sum(
            (p.units for p in pending if p.action_id == action_id), D(0)
        )
        return lot_units + pend_units

    def apply_demerger(dem: Demerger) -> None:
        for lot in lots:
            if lot.units > 0 and lot.acq_date < dem.date:
                lot.cost *= dem.pct
        for p in pending:
            p.adjustment *= dem.pct

    for day in dates:
        # Corporate action steps before the day's events. A credit runs after other steps.
        if s.demerger and s.demerger.date == day:
            apply_demerger(s.demerger)
        if action.date == day:
            for account in s.accounts:
                held = sum(
                    (
                        lot.units
                        for lot in lots
                        if lot.account == account
                        and lot.units > 0
                        and lot.acq_date < action.date
                    ),
                    D(0),
                )
                units = (held * D(1) / D(1)).to_integral_value(rounding=ROUND_FLOOR)
                if units > 0:
                    if action.allotment == action.date:
                        seq += 1
                        lots.append(
                            _Lot(account, day, units, D(0), "BONUS", action.id, seq)
                        )
                    else:
                        pending.append(_Pending(action.id, account, units, action.allotment))
        if action.allotment == day and action.allotment != action.date:
            for p in [p for p in pending if p.action_id == action.id]:
                pending.remove(p)
                seq += 1
                lots.append(
                    _Lot(p.account, day, p.units, p.adjustment, "BONUS", action.id, seq)
                )
        day_events = [e for e in all_events if e[0] == day]
        for _d, _prio, kind, obj in day_events:
            if kind == "buy":
                b = obj
                seq += 1
                lots.append(_Lot(b.account, b.day, b.qty, b.amount, "BUY", None, seq))
            elif kind == "tin":
                t = obj
                seq += 1
                lots.append(
                    _Lot(t.account, t.acq_date, t.qty, t.amount, "TRANSFER_IN", None, seq)
                )
            elif kind == "tout":
                t = obj
                qty = t.qty
                for lot in active_lots(t.account):
                    if qty <= 0:
                        break
                    take = min(qty, lot.units)
                    lot.units -= take
                    if lot.action_id is not None and take > 0:
                        tracker.left_units[lot.action_id] = (
                            tracker.left_units.get(lot.action_id, D(0)) + take
                        )
                    qty -= take
                if qty > 0:
                    raise AssertionError("model transfer out ran out of units")
            elif kind == "sell":
                x = obj
                qty_left = x.qty
                total_qty = x.qty
                amount_rem = x.amount
                while qty_left > 0:
                    active = active_lots(x.account)
                    if not active:
                        raise AssertionError("model sale ran out of units")
                    lot = active[0]
                    take = min(qty_left, lot.units)
                    cost_slice = lot.cost * take / lot.units
                    if take == qty_left:
                        sale_slice = amount_rem
                    else:
                        sale_slice = x.amount * take / total_qty
                        amount_rem -= sale_slice
                    lot.units -= take
                    lot.cost -= cost_slice
                    rows.append(
                        _Row(
                            sell_date=day,
                            account=x.account,
                            acq_date=lot.acq_date,
                            units=take,
                            cost=cost_slice,
                            sale=sale_slice,
                            gain=_q2(sale_slice) - _q2(cost_slice),
                        )
                    )
                    qty_left -= take

        # Decision 2: all sales of the day are applied; now the bonus units still held at the end
        # of the day receive the ignored loss for every qualifying loss slice of this day.
        day_rows = [r for r in rows if r.sell_date == day]
        loss_by_action: dict[int, Decimal] = {}
        for r in day_rows:
            if r.gain >= 0:
                continue
            # Action (there is one in the generated ledger, but keep the loop general).
            rec = action.date
            if not (rec < day <= _add_months(rec, 9)):
                continue
            if not (_add_months(rec, -3) <= r.acq_date < rec and r.acq_date < action.date):
                continue
            tracked = held_units(action.id)
            left = tracker.left_units.get(action.id, D(0))
            if left > 0:
                incoming = [
                    t
                    for t in s.transfers_in
                    if rec <= t.day <= day and t.qty > 0
                ]
                incoming_units = sum((t.qty for t in incoming), D(0))
                incoming_accounts = {t.account for t in incoming}
                held_in_incoming = sum(
                    (
                        lot.units
                        for lot in lots
                        if lot.units > 0 and lot.account in incoming_accounts
                    ),
                    D(0),
                )
                moved = min(left, incoming_units, held_in_incoming)
            else:
                moved = D(0)
            if tracked + moved > 0:
                loss = -(_q2(r.sale) - _q2(r.cost))
                total_units = tracked + moved
                if moved > 0 and tracked > 0:
                    tracked_part = (loss * tracked / total_units).quantize(
                        PAISE, rounding=ROUND_FLOOR
                    )
                elif tracked > 0:
                    tracked_part = loss
                else:
                    tracked_part = D(0)
                r.gain = D(0)
                r.ignored = loss
                r.unallocated = loss - tracked_part
                if tracked_part > D(0):
                    loss_by_action[action.id] = (
                        loss_by_action.get(action.id, D(0)) + tracked_part
                    )
        for action_id, total in loss_by_action.items():
            if total <= 0:
                continue
            targets: list[tuple[int, int, str, object, Decimal]] = []
            for lot in active_lots():
                if lot.action_id == action_id:
                    targets.append((lot.account, 0, "lot", lot, lot.units))
            for p in pending:
                if p.action_id == action_id:
                    targets.append((p.account, 1, "pending", p, p.units))
            targets.sort(key=lambda t: (t[0], t[1]))
            total_units = sum((t[4] for t in targets), D(0))
            if total_units <= 0:
                continue
            remaining = total
            for i, (_acct, _kind, typ, obj, units) in enumerate(targets):
                if i == len(targets) - 1:
                    share = remaining
                else:
                    share = (total * units / total_units).quantize(
                        PAISE, rounding=ROUND_FLOOR
                    )
                    if share > remaining:
                        share = remaining
                if typ == "lot":
                    obj.cost += share
                else:
                    obj.adjustment += share
                remaining -= share

    open_lots = sorted(
        (
            (lot.account, lot.acq_date, lot.units, lot.cost, lot.event_type)
            for lot in lots
            if lot.units > 0
        ),
    )
    return ModelResult(lots=open_lots, rows=rows)


def _create_account(w: World, ext: str) -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('mf_folio', 'Test AMC', ?, ?, '2026-01-01')",
                (ext, PAN_A),
            ).lastrowid
        )


def _insert_action(w: World, inst: int, day: str, allotment: str, *, demerger_pct: str | None = None) -> int:
    with write_tx(w.conn):
        if demerger_pct is None:
            return int(
                w.conn.execute(
                    """
                    INSERT INTO corporate_actions (
                        instrument_id, action_kind, ex_date, record_date, allotment_date,
                        ratio_num, ratio_den, source, created_at
                    ) VALUES (?, 'BONUS', ?, ?, ?, '1', '1', 'manual', '2026-01-01')
                    """,
                    (inst, day, day, allotment),
                ).lastrowid
            )
        return int(
            w.conn.execute(
                """
                INSERT INTO corporate_actions (
                    instrument_id, action_kind, ex_date, ratio_num, ratio_den, detail, source, created_at
                ) VALUES (?, 'DEMERGER', ?, '1', '1', ?, 'manual', '2026-01-01')
                """,
                (inst, day, '{"retained_cost_pct": "' + demerger_pct + '"}'),
            ).lastrowid
        )


@dataclass
class Built:
    world: World
    inst: int
    scenario: Scenario


def _make_scenario(
    rng: random.Random, accounts: list[int], *, transfer: bool, gap_sale: bool, multi_sale_day: bool = True
) -> Scenario:
    buys: list[Buy] = []
    # Buy dates Jan-May 2025 (some within 3 months before 1 Jun, some outside).
    buy_accounts = accounts[:1] if transfer else list(accounts)
    for acct in buy_accounts:
        for day in _dates(rng, date(2025, 1, 5), date(2025, 5, 25), rng.randint(1, 2)):
            qty = rng.randint(40, 90)
            amount = qty * rng.randint(80, 300)
            buys.append(Buy(acct, day, D(qty), D(amount)))
    action = Action(1, date(2025, 6, 1), date(2025, 6, rng.randint(12, 20)))
    dem = Demerger(date(2025, 10, 15), D(rng.choice(["0.5", "0.6", "0.75", "0.8"])))

    buys_by_acc: dict[int, Decimal] = {}
    for b in buys:
        buys_by_acc[b.account] = buys_by_acc.get(b.account, D(0)) + b.qty
    bonus_by_acc = {a: buys_by_acc.get(a, D(0)) for a in accounts}

    sells: list[Sell] = []
    tout: list[TransferOut] = []
    tin: list[TransferIn] = []

    def sale(acct: int, day: date, qty: Decimal, price: int) -> None:
        if qty > 0:
            sells.append(Sell(acct, day, qty, qty * D(price)))

    if transfer:
        # Move originals plus k bonus units to B (own account), and gift g of the remaining
        # bonus units out of the PAN. k and g vary randomly, including k=0 and k=N.
        acct_a = accounts[0]
        acct_b = accounts[1]
        n_units = int(buys_by_acc.get(acct_a, D(0)))
        k = rng.randint(0, n_units)
        g = rng.randint(0, max(0, n_units - k))
        for b in buys:
            if b.account == acct_a:
                tin.append(TransferIn(acct_b, date(2025, 6, 25), b.qty, b.amount, b.day))
        if k > 0:
            tin.append(
                TransferIn(
                    acct_b,
                    date(2025, 6, 25),
                    D(k),
                    D("1"),
                    action.allotment,
                )
            )
        moved_qty = sum((t.qty for t in tin), D(0))
        if moved_qty > 0:
            tout.append(TransferOut(acct_a, date(2025, 6, 25), moved_qty, D("1")))
        if g > 0:
            tout.append(TransferOut(acct_a, date(2025, 6, 27), D(g), D("1")))
        # Sell the moved originals in B at a loss on 15 Sep, leaving moved bonus units in B
        # (if any) and tracked bonus units in A (if not gifted).
        if n_units > 0:
            avg_cost = sum((b.amount for b in buys if b.account == acct_a), D(0)) / D(n_units)
            price = max(1, int(avg_cost * D(str(rng.choice([0.3, 0.5, 0.7, 0.9])))))
            sale(acct_b, date(2025, 9, 15), D(n_units), price)
        # After the demerger, sell the remaining bonus units held in both accounts.
        if k > 0:
            sale(acct_b, date(2025, 12, 15), D(k), rng.randint(30, 500))
        if n_units - k - g > 0:
            sale(acct_a, date(2025, 12, 15), D(n_units - k - g), rng.randint(30, 500))
    else:
        # A sale between the record date and the allotment date counts due bonus units as held.
        remaining_by_acc = {a: buys_by_acc.get(a, D(0)) for a in accounts}
        if gap_sale:
            for acct in accounts[:1]:
                orig = remaining_by_acc[acct]
                if orig > 0 and bonus_by_acc.get(acct, D(0)) >= 2:
                    qty = min(orig, D(rng.randint(5, max(5, min(20, int(orig))))))
                    sale(acct, date(2025, 6, 10), qty, rng.randint(30, 500))
                    remaining_by_acc[acct] -= qty
        # Same day: every account sells; the first account's sale consumes all originals plus one
        # bonus unit, so original and bonus slices are sold on one day.
        for i, acct in enumerate(accounts):
            orig = remaining_by_acc[acct]
            bonus = bonus_by_acc.get(acct, D(0))
            total = orig + bonus
            if i == 0 and bonus >= 2 and orig >= 1:
                qty = orig + 1
            else:
                qty = min(total, D(rng.randint(5, max(5, min(25, int(total))))))
            sale(acct, date(2025, 9, 15), qty, rng.randint(30, 500))
            remaining_by_acc[acct] = total - qty
        # A later sale after the demerger, so the scaled bonus cost is used.
        if multi_sale_day:
            for acct in accounts:
                left = remaining_by_acc[acct]
                if left <= 0:
                    continue
                qty = min(left, D(rng.randint(1, max(1, int(left)))))
                sale(acct, date(2025, 12, 15), qty, rng.randint(30, 500))

    # Guard against over-selling after the gap sale by an upper bound model check; the quantities
    # above are deliberately small relative to the lots, and the model asserts if not.
    return Scenario(accounts, buys, action, dem, tout, tin, sells)


def _build_world(
    tmp_path: Path,
    name: str,
    s: Scenario,
    *,
    sale_order: list[int] | None = None,
) -> Built:
    sub = tmp_path / name
    sub.mkdir(parents=True)
    w = World(sub)
    for i in range(len(s.accounts)):
        _create_account(w, f"F{i}")
    inst = w.instrument()
    for b in s.buys:
        w.buy(b.account, inst, b.day.isoformat(), str(b.qty), str(b.amount))
    _insert_action(w, inst, s.action.date.isoformat(), s.action.allotment.isoformat())
    if s.demerger:
        _insert_action(
            w,
            inst,
            s.demerger.date.isoformat(),
            s.demerger.date.isoformat(),
            demerger_pct=str((s.demerger.pct * 100).normalize()),
        )
    for t in s.transfers_out:
        w.event(t.account, inst, "TRANSFER_OUT", t.day.isoformat(), str(t.qty), str(t.amount))
    for t in s.transfers_in:
        w.event(
            t.account,
            inst,
            "TRANSFER_IN",
            t.day.isoformat(),
            str(t.qty),
            str(t.amount),
            detail={
                "original_acq_date": t.acq_date.isoformat(),
                "acquired_known": True,
                "cost_known": True,
            },
        )
    indexed = list(enumerate(s.sells))
    if sale_order is not None:
        # Reorder only the same-day sales (their relative order in the ledger).
        day_groups: dict[date, list[tuple[int, Sell]]] = {}
        for pair in indexed:
            day_groups.setdefault(pair[1].day, []).append(pair)
        ordered: list[Sell] = []
        for day in sorted(day_groups, key=lambda _d: next(i for i, x in indexed if x.day == _d)):
            group = day_groups[day]
            if len(group) > 1 and len(group) == len(sale_order):
                ordered.extend(group[j][1] for j in sale_order)
            else:
                ordered.extend(x for _i, x in group)
        indexed = list(enumerate(ordered))
    for _i, x in indexed:
        w.sell(x.account, inst, x.day.isoformat(), str(x.qty), str(x.amount))
    return Built(w, inst, s)


def _compare_app_to_model(built: Built) -> None:
    w = built.world
    inst = built.inst
    s = built.scenario
    model = _model(s)
    ledger = load_ledger(w.conn, as_of=date(2026, 3, 31))
    rep = replay_lots(ledger)
    app_lots = sorted(
        (
            (lot.account_id, lot.acq_date, lot.remaining_units, lot.remaining_cost, lot.event_type)
            for lot in rep.open_lots
            if lot.instrument_id == inst and lot.remaining_units > 0
        ),
    )
    assert len(app_lots) == len(model.lots), (app_lots, model.lots)
    for a, m in zip(app_lots, model.lots, strict=False):
        assert a[0] == m[0] and a[1] == m[1] and a[4] == m[4], (a, m)
        assert a[2] == m[2], (a, m)
        assert abs(a[3] - m[3]) <= D("0.05"), (a, m)
    gains = realized_gains(ledger, "2025-26", PAN_A)
    app_rows = sorted(
        (r.sell_date, r.units, r.actual_cost, r.sale_consideration, r.gain, r.bonus_stripping_loss_ignored, r.bonus_stripping_unallocated_loss)
        for r in gains.rows
    )
    model_rows = sorted(
        (r.sell_date, _q2(r.units), _q2(r.cost), _q2(r.sale), _q2(r.gain), _q2(r.ignored), _q2(r.unallocated))
        for r in model.rows
    )
    assert len(app_rows) == len(model_rows), (app_rows, model_rows)
    for a, m in zip(app_rows, model_rows, strict=False):
        assert a[0] == m[0], (a, m)
        assert a[1] == m[1], (a, m)
        assert abs(a[2] - m[2]) <= D("0.05"), (a, m)
        assert abs(a[3] - m[3]) <= D("0.05"), (a, m)
        assert abs(a[4] - m[4]) <= D("0.05"), (a, m)
        assert abs(a[5] - m[5]) <= D("0.05"), (a, m)
        assert abs(a[6] - m[6]) <= D("0.05"), (a, m)


@pytest.mark.parametrize("seed", range(12))
def test_random_cases_match_the_independent_law_model(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    accounts = [3, 4]  # World creates PAN accounts 1 and 2 first, then these folios.
    s = _make_scenario(
        rng,
        accounts,
        transfer=(seed % 2 == 0),
        gap_sale=(seed % 3 == 0),
        multi_sale_day=True,
    )
    built = _build_world(tmp_path, f"s{seed}", s)
    try:
        _compare_app_to_model(built)
    finally:
        built.world.conn.close()


@pytest.mark.parametrize("seed", range(3))
def test_every_same_day_sale_entry_order_gives_the_same_gains_and_tax(
    tmp_path: Path, seed: int
) -> None:
    rng = random.Random(100 + seed)
    # Three accounts, each with a sale on the same day.
    accounts = [3, 4, 5]
    s = _make_scenario(rng, accounts, transfer=False, gap_sale=False, multi_sale_day=False)
    # Keep only the same-day 15 Sep sales plus any earlier/later ones; all three accounts sell that day.
    assert len([x for x in s.sells if x.day == date(2025, 9, 15)]) == 3
    outcomes = []
    for perm in itertools.permutations(range(3)):
        built = _build_world(tmp_path, f"o{seed}_{''.join(map(str, perm))}", s, sale_order=list(perm))
        try:
            gains = realized_gains(
                load_ledger(built.world.conn, as_of=date(2026, 3, 31)), "2025-26", PAN_A
            )
            rows = sorted(
                (
                    r.sell_date,
                    r.units,
                    r.actual_cost,
                    r.sale_consideration,
                    r.gain,
                    r.bonus_stripping_loss_ignored,
                    r.bonus_stripping_unallocated_loss,
                )
                for r in gains.rows
            )
            outcomes.append((rows, gains.stcg_111a_gain, gains.ltcg_112a_gain, gains.estimated_stcg_111a_tax))
        finally:
            built.world.conn.close()
    for outcome in outcomes[1:]:
        assert outcome == outcomes[0]


@pytest.mark.parametrize("seed", range(8))
def test_no_bonus_random_ledgers_match_with_bonus_step_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    import chavanni.core.ledger.engine as engine

    rng = random.Random(300 + seed)
    sub = tmp_path / f"nobonus{seed}"
    sub.mkdir()
    w = World(sub)
    try:
        f1 = _create_account(w, "F1")  # ids 3, 4 after World's id 1 and 2
        f2 = _create_account(w, "F2")
        inst = w.instrument("mutual_fund", "No Bonus Fund", f"INF{seed:03d}Z01011")
        # Same-day transfer-in followed by a purchase: order decides FIFO cost, as on main.
        w.event(
            f1,
            inst,
            "TRANSFER_IN",
            "2025-05-10",
            "100",
            "5000",
            detail={"original_acq_date": "2025-05-10", "acquired_known": True, "cost_known": True},
        )
        w.buy(f1, inst, "2025-05-10", "100", "9000")
        w.sell(f1, inst, "2025-09-01", "100", "10000")
        qty2 = rng.randint(20, 100)
        w.buy(f2, inst, "2025-05-10", str(qty2), str(qty2 * rng.randint(50, 200)))
        qty_in = rng.randint(10, 50)
        if seed % 2 == 0:
            w.event(
                f2,
                inst,
                "TRANSFER_IN",
                "2025-05-10",
                str(qty_in),
                str(qty_in * rng.randint(20, 80)),
                detail={
                    "original_acq_date": "2025-05-10",
                    "acquired_known": True,
                    "cost_known": True,
                },
            )
        sell2 = rng.randint(1, qty2 + (qty_in if seed % 2 == 0 else 0))
        w.sell(f2, inst, "2025-08-15", str(sell2), str(sell2 * rng.randint(60, 250)))
        # A CDSL row in the same PAN's demat account (id 1), same day as the folio events.
        w.event(
            w.acc_a,
            inst,
            "TRANSFER_IN",
            "2025-05-10",
            str(rng.randint(1, 30)),
            "0",
            detail={"cdsl_depository_txn": True, "narration": "Market Purchase"},
        )
        ledger = load_ledger(w.conn, as_of=date(2026, 3, 31))

        def snapshot() -> tuple:
            rep = replay_lots(ledger)
            lots = sorted(
                (
                    lot.account_id,
                    lot.instrument_id,
                    lot.acq_date,
                    lot.event_type,
                    lot.remaining_units,
                    lot.remaining_cost,
                    lot.remaining_fees,
                    lot.cost_known,
                    lot.acquired_known,
                    lot.split_date,
                )
                for lot in rep.open_lots
            )
            matches = sorted(
                (
                    m.sell_event_id,
                    m.lot_id,
                    m.account_id,
                    m.units,
                    m.cost_amount,
                    m.sale_amount,
                    m.sell_date,
                )
                for m in rep.closed_matches
            )
            gains = realized_gains(ledger, "2025-26", PAN_A, replay=rep)
            rows = sorted(
                (
                    r.sell_event_id,
                    r.lot_id,
                    r.actual_cost,
                    r.sale_consideration,
                    r.gain,
                    r.bonus_stripping_loss_ignored,
                    r.bonus_stripping_cost_adjustment,
                )
                for r in gains.rows
            )
            return lots, matches, rows

        active = snapshot()
        with monkeypatch.context() as m:
            m.setattr(engine, "apply_bonus_stripping_day", lambda *a, **k: [])
            switched_off = snapshot()
        assert active == switched_off
    finally:
        w.conn.close()
