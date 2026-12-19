"""Property test for sale-order certainty (issue #129).

A small independent FIFO calculator tries the unknown units at every position in the queue (and
splits one lot over two positions). The replay may mark known only units sold in every case, and
must mark every such unit known. Adding a bonus, split and statements before/after exercises the
common scale of units.
"""

from __future__ import annotations

import itertools
import os
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pytest

from chavanni.core.ledger.engine import replay_lots
from chavanni.core.ledger.models import ZERO, bonus_lot_id
from test_unknown_date_order import OPEN_UNKNOWN, Book

D = Decimal
SEEDS = int(os.environ.get("SALE_ORDER_PROPERTY_SEEDS", "14"))
TOL = Decimal("0.000001")


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _near(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= TOL


def _make_case(seed: int) -> dict:
    rng = random.Random(seed)
    pair = rng.random() < 0.5
    b = Book(as_of="2026-06-01")
    demat = b.account("D001", kind="demat", institution="CDSL")
    broker = b.account("Z001", kind="broker", institution="Zerodha") if pair else None
    inst = b.instrument(kind="mutual_fund", name="Property Fund")
    lots: list[dict] = []
    statements: list[dict] = []

    # Known buys in the demat account first (before statements and broker buys).
    buy_dates = ["2024-09-05", "2024-09-20", "2024-10-04", "2024-10-12"]
    rng.shuffle(buy_dates)
    n_demat_buys = rng.randint(1, 2)
    for k in range(n_demat_buys):
        day = buy_dates[k]
        qty = D(rng.randint(5, 20))
        if rng.random() < 0.5:
            qty += D(rng.randint(0, 999)) / D(1000)
        amt = (qty * D(rng.randint(50, 120))).quantize(D("0.01"))
        eid = b.event("BUY", day, str(qty), str(amt), acc=demat, inst=inst, price=str(amt / qty))
        lots.append(
            {
                "id": eid,
                "account": demat,
                "units": qty,
                "queue_day": _d(day),
                "acq_day": _d(day),
                "known": True,
                "cost": amt,
                "event": eid,
            }
        )

    # Statements (some without the share before an unknown opening balance) and unknown lots.
    snap_dates = ["2024-11-01", "2024-11-15", "2024-12-01"]
    rng.shuffle(snap_dates)
    snap_days = sorted(_d(day) for day in snap_dates[: rng.randint(0, 2)])
    for snap_day in snap_days:
        b.snapshot(demat, inst, snap_day.isoformat(), "0")
    n_unknown = rng.randint(1, 2)
    stmt_dates = sorted(["2024-12-10", "2024-12-20"][:n_unknown])
    unknown_events = []
    prior_units = sum((lot["units"] for lot in lots if lot["account"] == demat), ZERO)
    for stmt_day in stmt_dates:
        base_day = _d(stmt_day)
        u = D(rng.randint(4, 15))
        if rng.random() < 0.3:
            u += D(rng.randint(1, 999)) / D(1000)
        q = prior_units + u
        eid = b.event(
            "OPENING_LOT",
            stmt_day,
            str(q),
            str(q * D("10")),
            acc=demat,
            inst=inst,
            price="10",
            detail=OPEN_UNKNOWN,
            statement_units=str(q),
        )
        prior_snaps = [sd for sd in snap_days if sd < base_day]
        lot = {
            "id": eid,
            "account": demat,
            "units": u,
            "initial_units": u,
            "queue_day": base_day,
            "acq_day": base_day,
            "known": False,
            "cost": ZERO,
            "event": eid,
            "latest": base_day,
            "earliest": None,
        }
        lots.append(lot)
        unknown_events.append(lot)
        statements.append({"day": base_day, "snaps": prior_snaps})
        prior_units += u
    # Every earlier statement of the account (balance rows and zero snapshots) bounds a later
    # unknown lot's earliest date to the day after the last one before its latest date.
    statement_days = sorted(
        set(snap_days) | {statement["day"] for statement in statements}
    )
    for lot in unknown_events:
        before = [day for day in statement_days if day < lot["latest"]]
        lot["earliest"] = (max(before) + timedelta(days=1)) if before else None

    # A broker buy after the statements, so it does not change the statement additions.
    if broker is not None:
        day = "2024-12-25"
        qty = D(rng.randint(5, 15))
        amt = qty * D(rng.randint(60, 110))
        eid = b.event("BUY", day, str(qty), str(amt), acc=broker, inst=inst, price=str(amt / qty))
        lots.append(
            {
                "id": eid,
                "account": broker,
                "units": qty,
                "queue_day": _d(day),
                "acq_day": _d(day),
                "known": True,
                "cost": amt,
                "event": eid,
            }
        )

    # Split and/or bonus after the statements, before any sale (mutual fund keeps fractions).
    action_specs = []
    if rng.random() < 0.6:
        action_specs.append(("SPLIT", "2025-01-10", rng.choice([("2", "1"), ("1", "2"), ("3", "2")])))
    if rng.random() < 0.6:
        action_specs.append(("BONUS", "2025-02-05", rng.choice([("1", "1"), ("1", "2"), ("2", "1")])))
    action_specs.sort(key=lambda x: x[1])
    for kind, ex, (num, den) in action_specs:
        # Assign the next action id exactly as Book.action does.
        action_id = sum(len(v) for v in b.actions.values()) + 1
        b.action(inst, kind, ex, num, den)
        action_specs[action_specs.index((kind, ex, (num, den)))] = (kind, ex, (num, den), action_id)

    # Apply actions to the independent lot list.
    for spec in action_specs:
        if len(spec) == 3:
            continue
        kind, ex, (num, den), action_id = spec
        ex_d = _d(ex)
        if kind == "SPLIT":
            factor = D(num) / D(den)
            for lot in lots:
                if lot["acq_day"] < ex_d:
                    lot["units"] *= factor
        else:
            for aid in sorted({lot["account"] for lot in lots}):
                held = sum(
                    (lot["units"] for lot in lots if lot["account"] == aid and lot["acq_day"] < ex_d),
                    ZERO,
                )
                if held > ZERO:
                    units = held * D(num) / D(den)
                    lots.append(
                        {
                            "id": bonus_lot_id(action_id, aid),
                            "account": aid,
                            "units": units,
                            "queue_day": ex_d,
                            "acq_day": ex_d,
                            "known": True,
                            "cost": ZERO,
                            "event": None,
                        }
                    )

    # Sales after actions; keep total demand within the recorded supply so this calculator
    # covers the exact two-extreme certainty case. Oversold sales are covered separately.
    sell_days = ["2025-03-10", "2025-04-05", "2025-05-02"]
    sales = []
    remaining_supply = sum((lot["units"] for lot in lots), ZERO)
    for day in sell_days[: rng.randint(1, 3)]:
        if remaining_supply < D("1"):
            break
        acc = rng.choice([a for a in (demat, broker) if a is not None])
        qty = D(rng.randint(1, 12))
        if rng.random() < 0.5:
            qty += D(rng.randint(0, 999)) / D(1000)
        qty = min(qty, remaining_supply)
        if qty <= ZERO:
            break
        price = D(rng.randint(80, 150))
        amt = (qty * price).quantize(D("0.01"))
        eid = b.event("SELL", day, str(qty), str(amt), acc=acc, inst=inst, price=str(price))
        sales.append({"id": eid, "day": _d(day), "units": qty, "account": acc, "amount": amt})
        remaining_supply -= qty

    return {
        "book": b,
        "demat": demat,
        "broker": broker,
        "inst": inst,
        "lots": lots,
        "sales": sales,
        "unknown_events": unknown_events,
        "initial_known": [lot for lot in lots if lot["known"] and lot["event"] is not None],
        "actions": action_specs,
    }


def _fifo_taken(
    case: dict,
    lot_order_keys: dict[int, Decimal],
    lots_override: list[dict] | None = None,
) -> dict[tuple[int, int], Decimal]:
    """Consume lots for each sale using the given queue ordering key for each lot."""
    accounts = [case["demat"]] + ([case["broker"]] if case["broker"] is not None else [])
    queues: dict[int, list[tuple[Decimal, int, Decimal]]] = {aid: [] for aid in accounts}
    order_counter = 0
    for lot in (lots_override if lots_override is not None else case["lots"]):
        key = lot_order_keys[lot["id"]]
        if key is None:
            continue
        queues[lot["account"]].append((key, order_counter, lot))
        order_counter += 1
    for aid in queues:
        queues[aid].sort(key=lambda item: (item[0], item[1]))
    remaining = {
        id(lot): lot["units"]
        for aid in queues
        for _k, _i, lot in queues[aid]
    }
    taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    pair = case["broker"] is not None
    for sale in case["sales"]:
        demand = sale["units"]
        if pair:
            source_order = [sale["account"]] + [a for a in accounts if a != sale["account"]]
        else:
            source_order = [case["demat"]]
        pos = {aid: 0 for aid in accounts}
        while demand > ZERO:
            heads = []
            for aid in source_order:
                q = queues[aid]
                if pos[aid] < len(q):
                    heads.append((q[pos[aid]][0], source_order.index(aid), aid))
            if not heads:
                break
            _key, _pr, aid = min(heads)
            lot = queues[aid][pos[aid]][2]
            avail = remaining[id(lot)]
            if avail <= ZERO:
                pos[aid] += 1
                continue
            take = min(demand, avail)
            remaining[id(lot)] = avail - take
            if lot["known"]:
                taken[(sale["id"], lot["id"])] += take
            demand -= take
            if remaining[id(lot)] <= ZERO:
                pos[aid] += 1
    return taken


def _feasible_slots(case: dict, unknown_lot: dict, known_dates: list[date]) -> list[tuple[int, Decimal]]:
    """Slots where this unknown lot can sit, with a representative ordering key."""
    earliest = unknown_lot.get("earliest")
    latest = unknown_lot["latest"]
    lo = earliest if earliest is not None else date.min
    out: list[tuple[int, Decimal]] = []
    for slot in range(len(known_dates) + 1):
        if slot == 0:
            low = lo
            high = min(latest, known_dates[0] - timedelta(days=1)) if known_dates else latest
        elif slot == len(known_dates):
            low = max(lo, known_dates[-1] + timedelta(days=1))
            high = latest
        else:
            low = max(lo, known_dates[slot - 1] + timedelta(days=1))
            high = min(latest, known_dates[slot] - timedelta(days=1))
        if low <= high:
            out.append((slot, Decimal(slot) * Decimal("10") - Decimal("5")))
    return out


def _expected_certain(case: dict) -> tuple[dict[tuple[int, int], Decimal], dict[tuple[int, int], Decimal]]:
    ordered_known = sorted(case["lots"], key=lambda lot: (lot["queue_day"], lot["id"]))
    known_lots = [lot for lot in ordered_known if lot["known"]]
    unknown = [lot for lot in ordered_known if not lot["known"]]
    known_dates = sorted({lot["queue_day"] for lot in known_lots})
    date_keys = {day: Decimal(idx) * Decimal("10") for idx, day in enumerate(known_dates)}
    base_keys: dict[int, Decimal] = {
        lot["id"]: date_keys[lot["queue_day"]] for lot in known_lots
    }
    slot_lists = []
    for lot in unknown:
        slots = _feasible_slots(case, lot, known_dates)
        if not slots:
            slots = [(0, Decimal("-5"))]
        slot_lists.append(slots)

    def _fresh_key(key: Decimal, used: set[Decimal]) -> Decimal:
        adj = key
        while adj in used:
            adj += Decimal("0.01")
        used.add(adj)
        return adj

    cases: list[tuple[list[dict] | None, dict[int, Decimal]]] = []
    # Whole unknown lots at every position.
    for combo in itertools.product(*slot_lists):
        keys = dict(base_keys)
        used = set(base_keys.values())
        for idx, (lot, (_slot, key)) in enumerate(zip(unknown, combo, strict=True)):
            keys[lot["id"]] = _fresh_key(key + Decimal(idx) * Decimal("0.01"), used)
        cases.append((None, keys))

    # Split each unknown lot's units over two positions, too, with the other unknown lots at
    # every position.
    for ui, lot in enumerate(unknown):
        slots = slot_lists[ui]
        if len(slots) < 2:
            continue
        other_unknown = [other for j, other in enumerate(unknown) if j != ui]
        other_lists = [slot_lists[j] for j in range(len(unknown)) if j != ui]
        other_combos = list(itertools.product(*other_lists)) if other_lists else [()]
        for a in range(len(slots)):
            for b in range(a + 1, len(slots)):
                sa, ka = slots[a]
                sb, kb = slots[b]
                if sa == sb:
                    continue
                for other_combo in other_combos:
                    first = dict(
                        lot,
                        id=-(lot["id"] * 100 + a * 10 + b + 1),
                        units=lot["units"] / 2,
                    )
                    second = dict(
                        lot,
                        id=-(lot["id"] * 100 + a * 10 + b + 2),
                        units=lot["units"] - first["units"],
                    )
                    keys = dict(base_keys)
                    used = set(base_keys.values())
                    for idx, (other_lot, (_oslot, okey)) in enumerate(
                        zip(other_unknown, other_combo, strict=True)
                    ):
                        keys[other_lot["id"]] = _fresh_key(
                            okey + Decimal(idx + 2) * Decimal("0.01"), used
                        )
                    keys[first["id"]] = _fresh_key(ka - Decimal("0.1"), used)
                    keys[second["id"]] = _fresh_key(kb + Decimal("0.1"), used)
                    split_lots = [
                        existing for existing in case["lots"] if existing["id"] != lot["id"]
                    ] + [
                        first,
                        second,
                    ]
                    cases.append((split_lots, keys))

    mins: dict[tuple[int, int], Decimal] = {}
    maxs: dict[tuple[int, int], Decimal] = {}
    for sale in case["sales"]:
        for lot in known_lots:
            mins[(sale["id"], lot["id"])] = Decimal("1e30")
            maxs[(sale["id"], lot["id"])] = ZERO
    for lots_override, keys in cases:
        taken = _fifo_taken(case, keys, lots_override)
        for key in mins:
            val = taken.get(key, ZERO)
            if val < mins[key]:
                mins[key] = val
            if val > maxs[key]:
                maxs[key] = val
    return mins, maxs


def _pr_known_units(rep) -> dict[tuple[int, int], Decimal]:
    out: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    for match in rep.closed_matches:
        if match.acquired_known:
            out[(match.sell_event_id, match.lot_id)] += match.units
    return out


@pytest.mark.parametrize("seed", range(SEEDS))
def test_unknown_sale_order_property(seed: int) -> None:
    case = _make_case(seed)
    book = case["book"]
    ledger = book.ledger()
    rep = replay_lots(ledger)
    mins, maxs = _expected_certain(case)
    pr = _pr_known_units(rep)
    all_keys = set(mins) | set(pr)
    for key in all_keys:
        expected_min = mins.get(key, ZERO)
        expected_max = maxs.get(key, ZERO)
        got = pr.get(key, ZERO)
        # Never more known than the minimum over every possible position (and split) of the
        # unknown units, and show every unit that is sold in every case as known.
        assert got <= expected_min + TOL, (seed, key, got, expected_min, expected_max)
        assert _near(got, expected_min), (seed, key, got, expected_min, expected_max)

    # After entering every unknown lot's date and cost, the replay equals the calculator's
    # single-position FIFO.
    b2 = Book(as_of="2026-06-01")
    acct_map = {}
    for aid, acc in book.accounts.items():
        acct_map[aid] = b2.account(acc.external_id, kind=acc.kind, institution=acc.institution)
    iid2 = b2.instrument(kind="mutual_fund", name="Property Fund")
    entered_days = ["2024-08-01", "2024-10-15"]
    entered_by_lot = {
        lot["id"]: entered_days[idx % len(entered_days)]
        for idx, lot in enumerate(case["unknown_events"])
    }
    for ev in book.events:
        detail = dict(ev.detail or {})
        if ev.event_type == "OPENING_LOT" and detail.get("opening_balance_only"):
            # Find the unknown lot units (opening added units) from the generated case.
            lot = next(item for item in case["unknown_events"] if item["event"] == ev.id)
            entered_day = entered_by_lot[lot["id"]]
            detail.update(
                cost_known=True,
                acquired_known=True,
                original_acq_date=entered_day,
                entered_for_units=str(lot["initial_units"]),
            )
            b2.event(
                ev.event_type,
                ev.trade_date.isoformat(),
                str(ev.quantity),
                str(lot["initial_units"] * D("10")),
                acc=acct_map[ev.account_id],
                inst=iid2,
                price=str(ev.price),
                detail=detail,
                statement_units=str(ev.quantity),
            )
        else:
            b2.event(
                ev.event_type,
                ev.trade_date.isoformat(),
                str(ev.quantity),
                str(ev.amount),
                acc=acct_map[ev.account_id],
                inst=iid2,
                price=str(ev.price),
                fees=str(ev.fees),
                detail=detail or None,
                statement_units=str(ev.statement_units) if ev.statement_units is not None else None,
            )
    for kind, ex, (num, den), _aid in case["actions"]:
        b2.action(iid2, kind, ex, num, den)
    rep2 = replay_lots(b2.ledger())
    # All lots are known now: choose the entered date for every old lot in the calculator.
    unknown_ids = {lot["id"] for lot in case["unknown_events"]}
    base_keys = {}
    def _entered_day(lot: dict) -> date:
        if lot["id"] in unknown_ids:
            return date.fromisoformat(entered_by_lot[lot["id"]])
        return lot["queue_day"]

    ordered_all = sorted(case["lots"], key=lambda lot: (_entered_day(lot), lot["id"]))
    entered_dates = sorted({_entered_day(lot) for lot in ordered_all})
    entered_keys = {
        day: Decimal(idx) * Decimal("10") for idx, day in enumerate(entered_dates)
    }
    for lot in ordered_all:
        base_keys[lot["id"]] = entered_keys[_entered_day(lot)]
    all_known_lots = [dict(lot, known=True) for lot in case["lots"]]
    exact_taken = _fifo_taken(case, base_keys, all_known_lots)
    pr2 = _pr_known_units(rep2)
    all_after_keys = set(exact_taken) | set(pr2)
    for key in all_after_keys:
        expected = exact_taken.get(key, ZERO)
        got = pr2.get(key, ZERO)
        assert _near(got, expected), (seed, key, got, expected)
