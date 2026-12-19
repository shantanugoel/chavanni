"""Seeded random ledgers with several demats and brokers (issue #154, review fixes).

Units per share never change with links; with known links each demat with its brokers is one
plain first-in-first-out queue, and other demats are touched only when it is empty. Unknown
links: every possible link assignment is replayed independently, and each sale that differs is
marked, while a sale that gives the same rounded figures under every assignment is not.
"""

from __future__ import annotations

import itertools
import os
import random
from collections import defaultdict, deque
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest

from chavanni.core.ledger.engine import replay_lots
from chavanni.core.tax.gains import realized_gains
from test_unknown_date_order import PAN, Book

SEEDS = int(os.environ.get("SALE_ORDER_SEEDS", "35"))
D = Decimal
FY = "2025-26"
START = date(2023, 1, 2)
PAISE = D("0.01")


def _day(step: int) -> date:
    return START + timedelta(days=step * 3)


def _paisa(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


class Story:
    """Demats D0.., brokers B0.., each broker settles into one demat for known links."""

    def __init__(self, seed: int, demats: int, brokers: int) -> None:
        rng = random.Random(f"links{seed}-{demats}-{brokers}")
        self.rng = rng
        self.demats, self.brokers = demats, brokers
        self.links: dict[str, str] = {
            f"B{b}": f"D{rng.randrange(demats)}" for b in range(brokers)
        }
        self.accounts = [f"D{d}" for d in range(demats)] + [f"B{b}" for b in range(brokers)]
        self.steps: list[tuple[str, str, int]] = []
        group_units: dict[str, int] = {f"D{d}": 0 for d in range(demats)}
        for _idx in range(rng.randint(12, 24)):
            acc = rng.choice(self.accounts)
            d = self.demat_of(acc)
            # A sale never exceeds its own demat group's queue; other demats stay untouched.
            if group_units[d] > 2 and rng.random() < 0.45:
                qty = rng.randint(1, group_units[d])
                self.steps.append(("sell", acc, qty))
                group_units[d] -= qty
            else:
                qty = rng.randint(1, 25)
                self.steps.append(("buy", acc, qty))
                group_units[d] += qty
        self.held = sum(group_units.values())

    def demat_of(self, account: str, links: dict[str, str] | None = None) -> str:
        if account.startswith("D"):
            return account
        mapping = links if links is not None else self.links
        return mapping.get(account, account)

    def _account_id_order(self, variant: int) -> tuple[list[str], dict[str, str]]:
        """Account creation order and external numbers for one id/number permutation."""
        names = list(self.accounts)
        if variant == 0:
            return names, {name: name for name in names}
        if variant == 1:
            return list(reversed(names)), {name: name for name in names}
        # Put external numbers in another order too (still unique names in the ledger).
        numbers = list(names)
        random.Random(f"numbers-{variant}-{self.demats}-{self.brokers}").shuffle(numbers)
        ext = dict(zip(names, numbers, strict=True))
        random.Random(f"order-{variant}-{self.demats}-{self.brokers}").shuffle(names)
        return names, ext

    def book(
        self,
        links: dict[str, str] | None = None,
        *,
        variant: int = 0,
    ) -> tuple[Book, dict[str, int], dict[int, int], dict[str, str]]:
        b = Book()
        order, ext = self._account_id_order(variant)
        ids: dict[str, int] = {}
        for name in order:
            if name.startswith("D"):
                ids[name] = b.account(ext[name], kind="demat", institution="CDSL")
            else:
                ids[name] = b.account(ext[name], kind="broker", institution="Broker")
        inst = b.instrument(name="Links Ltd")
        step_of: dict[int, int] = {}
        for idx, (kind, acc, qty) in enumerate(self.steps):
            ev = b.event(
                kind.upper(),
                _day(idx).isoformat(),
                str(qty),
                str(qty * 10),
                acc=ids[acc],
                inst=inst,
                price="10",
            )
            step_of[ev] = idx
        ledger = b.ledger()
        mapping = dict(self.links if links is None else links)
        ledger.account_links = {ids[broker]: ids[demat] for broker, demat in mapping.items()}
        return ledger, ids, step_of, mapping

    def calculator(self, links: dict[str, str] | None = None):
        """Plain FIFO per demat with its brokers; other demats are not touched."""
        mapping = dict(self.links if links is None else links)
        queues: dict[str, deque[list[object]]] = {
            f"D{d}": deque() for d in range(self.demats)
        }
        remaining = {name: 0 for name in self.accounts}
        sold: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
        for idx, (kind, acc, qty) in enumerate(self.steps):
            d = self.demat_of(acc, mapping)
            if kind == "buy":
                remaining[acc] += qty
                queues[d].append([idx, D(qty), acc])
                continue
            left = D(qty)
            queue = queues[d]
            while left > 0 and queue:
                origin, have, origin_acc = queue[0]
                take = min(left, have)
                sold[idx, int(origin)] += take
                remaining[str(origin_acc)] -= int(take)
                queue[0][1] = have - take
                left -= take
                if queue[0][1] <= 0:
                    queue.popleft()
            assert left == 0, (idx, acc, left, self.steps)
        return sold, remaining


def _app_sales(ledger, step_of: dict[int, int]):
    rep = replay_lots(ledger)
    known: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for m in rep.closed_matches:
        if m.sell_event_type != "SELL":
            continue
        assert m.acquired_known
        origin = m.origin_event_id if m.origin_event_id is not None else m.lot_id
        known[step_of[m.sell_event_id], step_of[origin]] += m.units
    units: dict[int, Decimal] = defaultdict(Decimal)
    for lot in rep.open_lots:
        units[lot.account_id] += lot.remaining_units
    return rep, known, units


@pytest.mark.parametrize(("demats", "brokers"), [(2, 2), (3, 2), (2, 3), (3, 3)])
def test_known_links_match_plain_fifo_per_demat_and_units_follow_lots(
    demats: int, brokers: int
) -> None:
    for seed in range(SEEDS):
        story = Story(seed, demats, brokers)
        sold, want_units = story.calculator()
        for variant in (0, 1, 2):
            ledger, ids, step_of, _links = story.book(variant=variant)
            rep, known, got_units = _app_sales(ledger, step_of)
            assert rep.unmatched_disposals == []
            assert known == sold, (seed, variant, story.steps)
            # Units leave the account that really held the lots taken from the demat queue.
            assert {
                ids[name]: D(units) for name, units in want_units.items() if units
            } == {aid: units for aid, units in got_units.items() if units}, (seed, variant)
            assert sum(got_units.values()) == story.held


def _outcome(ledger) -> dict[int, tuple[object, ...]]:
    rep = replay_lots(ledger)
    report = realized_gains(ledger, FY, PAN, replay=rep)
    by: dict[int, list[tuple[object, ...]]] = defaultdict(list)
    for row in report.rows:
        by[row.sell_event_id].append(
            (
                row.acq_date,
                row.term,
                row.units,
                _paisa(row.cost_of_acquisition),
                _paisa(row.gain),
                _paisa(row.sale_consideration),
            )
        )
    out = {
        sid: tuple(sorted(rows, key=repr)) for sid, rows in by.items()
    }
    for row in report.incomplete_rows:
        out[row.sell_event_id] = (("incomplete",),)
    return out


@pytest.mark.parametrize(("demats", "brokers"), [(2, 2), (3, 1), (2, 1)])
def test_unknown_links_mark_each_differing_sale_and_leave_same_ones_unmarked(
    demats: int, brokers: int
) -> None:
    for seed in range(60):
        story = Story(seed, demats, brokers)
        ledger0 = story.book(links={})[0]
        base_report = realized_gains(ledger0, FY, PAN, replay=replay_lots(ledger0))
        base_outcome = _outcome(ledger0)
        marked: dict[int, bool] = {}
        for row in base_report.rows:
            marked[row.sell_event_id] = bool(row.rule_note)
        for row in base_report.incomplete_rows:
            marked[row.sell_event_id] = bool(
                row.note and "another demat" in row.note
            )
        # Every possible assignment of the brokers that have rows of this share.
        brokers_here = sorted(
            {
                acc
                for kind, acc, _qty in story.steps
                if kind == "buy" and acc.startswith("B")
            }
        )
        all_assignments = list(
            itertools.product([f"D{d}" for d in range(demats)], repeat=len(brokers_here))
        )
        outcomes = [base_outcome]
        for assignment in all_assignments:
            mapping = dict(zip(brokers_here, assignment, strict=True))
            ledger = story.book(links=mapping)[0]
            outcomes.append(_outcome(ledger))
        for sid, shown in base_outcome.items():
            differing = any(other.get(sid) != shown for other in outcomes[1:]) or len(
                {repr(other.get(sid)) for other in outcomes}
            ) > 1
            assert marked.get(sid, False) == differing, (
                seed,
                sid,
                story.steps,
                base_report.rows,
            )


def _rich_story(seed: int):
    rng = random.Random(f"rich{seed}")
    b = Book()
    d0 = b.account("D0", kind="demat", institution="CDSL")
    d1 = b.account("D1", kind="demat", institution="CDSL")
    z0 = b.account("Z0", kind="broker", institution="Zerodha")
    z1 = b.account("Z1", kind="broker", institution="Groww")
    accounts = [d0, d1, z0, z1]
    inst = b.instrument(name="Rich Ltd")
    day = date(2020, 1, 1)
    for idx in range(8):
        acc = rng.choice(accounts)
        qty = rng.randint(1, 15)
        price = D(rng.choice(["10.00", "33.33", "12.34", "7.77", "18.50"]))
        amount = qty * price
        fee = D(rng.choice(["0", "7.50", "12.34"]))
        b.event(
            "BUY",
            (day + timedelta(days=idx * 5)).isoformat(),
            str(qty),
            str(amount),
            acc=acc,
            inst=inst,
            price=str(price),
            fees=str(fee),
        )
    action_day = (day + timedelta(days=19)).isoformat()
    if seed % 3 == 0:
        b.action(inst, "SPLIT", action_day, "2", "1")
    elif seed % 3 == 1:
        b.action(inst, "BONUS", action_day, "1", "1")
    for idx in range(4):
        acc = rng.choice(accounts)
        qty = rng.randint(1, 3)
        price = D("25.00")
        b.event(
            "SELL",
            (day + timedelta(days=50 + idx * 5)).isoformat(),
            str(qty),
            str(qty * price),
            acc=acc,
            inst=inst,
            price=str(price),
            fees="5.25",
            detail={"stt": "1.75"},
        )
    return b, [d0, d1], [z0, z1], inst


def test_rich_random_unknown_links_mark_only_rounded_differences():
    from chavanni.core.ledger.engine import compute_holdings
    from chavanni.core.ledger.quality import DEMAT_LINK_UNVERIFIED, holding_quality

    for seed in range(80):
        b, demats, brokers, inst = _rich_story(seed)
        ledger0 = b.ledger()
        rep0 = replay_lots(ledger0)
        report0 = realized_gains(ledger0, FY, PAN, replay=rep0)
        base_outcome = _outcome(ledger0)
        base_held = {
            h.instrument_id: _paisa(h.cost_basis) if h.cost_basis is not None else None
            for h in compute_holdings(ledger0, rep0, pan=PAN)
        }
        marked = {r.sell_event_id: bool(r.rule_note) for r in report0.rows}
        outcomes = [base_outcome]
        held_outcomes = [base_held]
        for assignment in itertools.product(range(len(demats)), repeat=len(brokers)):
            mapping = {}
            ledger = b.ledger()
            # Find account ids by external id: D0,D1,Z0,Z1
            by_ext = {a.external_id: aid for aid, a in ledger.accounts.items()}
            for idx, broker_name in enumerate(["Z0", "Z1"]):
                mapping[by_ext[broker_name]] = by_ext[f"D{assignment[idx]}"]
            ledger.account_links = mapping
            outcomes.append(_outcome(ledger))
            held_outcomes.append(
                {
                    h.instrument_id: _paisa(h.cost_basis) if h.cost_basis is not None else None
                    for h in compute_holdings(ledger, replay_lots(ledger), pan=PAN)
                }
            )
        for sid, _shown in base_outcome.items():
            differing = len({repr(o.get(sid)) for o in outcomes}) > 1
            assert marked.get(sid, False) == differing, (
                seed,
                sid,
                b.actions,
                report0.rows,
            )
        # Held cost too: marked exactly when the holding's cost figure differs.
        assert set(base_held) == {inst}
        held_differs = len({repr(o.get(inst)) for o in held_outcomes}) > 1
        h = compute_holdings(ledger0, rep0, pan=PAN)[0]
        q = holding_quality(ledger0, h, replay=rep0, pan=PAN)
        codes = {r.code for r in q.reasons}
        assert (DEMAT_LINK_UNVERIFIED in codes) == held_differs, (
            seed,
            base_held,
            held_outcomes,
            q,
        )


def test_known_group_queue_is_emptied_before_other_demats_for_every_id_order():
    for variant in range(4):
        b = Book()
        # Creation order and external numbers vary; the FIFO answer must not.
        specs = [("D0", "demat", "CDSL"), ("D1", "demat", "CDSL"), ("Z0", "broker", "Zerodha")]
        order = list(specs)
        random.Random(f"underflow-order-{variant}").shuffle(order)
        numbers = [s[0] for s in specs]
        random.Random(f"underflow-numbers-{variant}").shuffle(numbers)
        ext = {orig: num for orig, num in zip([s[0] for s in specs], numbers, strict=True)}
        ids = {}
        for orig, kind, inst_name in order:
            ids[orig] = b.account(ext[orig], kind=kind, institution=inst_name)
        inst = b.instrument()
        d0_buy = b.event("BUY", "2020-01-01", "10", "50", acc=ids["D0"], inst=inst, price="5")
        d1_buy = b.event("BUY", "2020-01-01", "10", "100", acc=ids["D1"], inst=inst, price="10")
        sell = b.event("SELL", "2025-06-02", "15", "300", acc=ids["Z0"], inst=inst, price="20")
        ledger = b.ledger()
        ledger.account_links = {ids["Z0"]: ids["D0"]}
        rep = replay_lots(ledger)
        origin_of = {}
        for m in rep.closed_matches:
            origin_of[m.origin_event_id] = m.units
        # The own demat+broker queue (D0) is used up completely before D1 is touched.
        assert origin_of == {d0_buy: D("10"), d1_buy: D("5")}, (variant, origin_of)
        assert sum(m.units for m in rep.closed_matches if m.sell_event_id == sell) == D("15")
        assert not rep.unmatched_disposals
        units_by_acc = defaultdict(Decimal)
        for lot in rep.open_lots:
            units_by_acc[lot.account_id] += lot.remaining_units
        assert {ids["D0"]: units_by_acc[ids["D0"]], ids["D1"]: units_by_acc[ids["D1"]]} == {
            ids["D0"]: D("0"),
            ids["D1"]: D("5"),
        }


def test_random_fee_and_stt_ledgers_mark_only_real_differences():
    for seed in range(60):
        rng = random.Random(f"fees{seed}")
        b = Book()
        d0 = b.account("D0", kind="demat", institution="CDSL")
        d1 = b.account("D1", kind="demat", institution="CDSL")
        z0 = b.account("Z0", kind="broker", institution="Zerodha")
        z1 = b.account("Z1", kind="broker", institution="Groww")
        accounts = [d0, d1, z0, z1]
        inst = b.instrument(name="Fee Ltd")
        day = date(2020, 1, 1)
        for idx in range(8):
            acc = rng.choice(accounts)
            qty = rng.randint(1, 15)
            price = D(rng.choice(["10.00", "33.33", "12.34", "7.77", "18.50"]))
            b.event(
                "BUY",
                (day + timedelta(days=idx * 5)).isoformat(),
                str(qty),
                str(qty * price),
                acc=acc,
                inst=inst,
                price=str(price),
                fees=rng.choice(["0", "7.50", "12.34"]),
            )
        for idx in range(4):
            acc = rng.choice(accounts)
            sell_day = day + timedelta(days=50 + idx * 5)
            if seed % 3 == 0 and idx == 1:
                # Same-day buy and sell in one account (speculative matching), and another
                # account buys the same day (ordinary same-day tie across accounts).
                qty_b = rng.randint(1, 5)
                b.event(
                    "BUY",
                    sell_day.isoformat(),
                    str(qty_b),
                    str(qty_b * D("18.00")),
                    acc=acc,
                    inst=inst,
                    price="18.00",
                    fees="2.00",
                )
                other = next(a for a in accounts if a != acc)
                b.event(
                    "BUY",
                    sell_day.isoformat(),
                    "2",
                    "34.00",
                    acc=other,
                    inst=inst,
                    price="17.00",
                    fees="1.00",
                )
            qty = rng.randint(1, 3)
            b.event(
                "SELL",
                sell_day.isoformat(),
                str(qty),
                str(qty * D("25.00")),
                acc=acc,
                inst=inst,
                price="25.00",
                fees="5.25",
                detail={"stt": "1.75"},
            )
        ledger0 = b.ledger()
        report0 = realized_gains(ledger0, FY, PAN, replay=replay_lots(ledger0))
        outcome0 = _outcome(ledger0)
        marked = {r.sell_event_id: bool(r.rule_note) for r in report0.rows}
        outcomes = [outcome0]
        for assignment in itertools.product(range(2), repeat=2):
            ledger = b.ledger()
            by_ext = {a.external_id: aid for aid, a in ledger.accounts.items()}
            ledger.account_links = {
                by_ext["Z0"]: by_ext[f"D{assignment[0]}"],
                by_ext["Z1"]: by_ext[f"D{assignment[1]}"],
            }
            outcomes.append(_outcome(ledger))
        for sid, _shown in outcome0.items():
            differing = len({repr(o.get(sid)) for o in outcomes}) > 1
            assert marked.get(sid, False) == differing, (
                seed,
                sid,
                report0.rows,
                outcomes,
            )
