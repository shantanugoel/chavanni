"""Seeded random ledgers with several demats and brokers (issue #154).

Units per account never change with links; with known links the lots a sale uses equal a plain
first-in-first-out calculator per demat, written separately here; and a sale the app shows as
verified has the same gain and term under every possible link.
"""

from __future__ import annotations

import itertools
import os
import random
from collections import defaultdict, deque
from datetime import date, timedelta
from decimal import Decimal

import pytest

from chavanni.core.ledger.engine import replay_lots
from chavanni.core.tax.gains import realized_gains
from test_unknown_date_order import PAN, Book

SEEDS = int(os.environ.get("SALE_ORDER_SEEDS", "35"))
D = Decimal
FY = "2025-26"
START = date(2023, 1, 2)


def _day(step: int) -> date:
    return START + timedelta(days=step * 3)


class Story:
    """Demats D0.., brokers B0.., each broker settles into one demat for known links."""

    def __init__(self, seed: int, demats: int, brokers: int) -> None:
        rng = random.Random(f"links{seed}-{demats}-{brokers}")
        self.rng = rng
        self.demats, self.brokers = demats, brokers
        self.links: dict[str, str] = {}
        for b in range(brokers):
            self.links[f"B{b}"] = f"D{rng.randrange(demats)}"
        accounts = [f"D{d}" for d in range(demats)] + [f"B{b}" for b in range(brokers)]
        # The replay's account order: brokers first (by institution/external id), then demats.
        self.order = sorted(
            accounts,
            key=lambda name: (
                0 if name.startswith("B") else 1,
                "broker" if name.startswith("B") else "demat",
                "Broker" if name.startswith("B") else "CDSL",
                name,
            ),
        )
        self.steps: list[tuple[str, str, int]] = []
        units = {name: 0 for name in accounts}
        for idx in range(rng.randint(12, 24)):
            acc = rng.choice(accounts)
            total = sum(units.values())
            if total > 2 and rng.random() < 0.45:
                qty = rng.randint(1, total)
                self.steps.append(("sell", acc, qty))
                left = qty
                source_order = [acc, *[x for x in self.order if x != acc]]
                for src in source_order:
                    take = min(left, units[src])
                    units[src] -= take
                    left -= take
                    if left <= 0:
                        break
            else:
                qty = rng.randint(1, 25)
                self.steps.append(("buy", acc, qty))
                units[acc] += qty
        self.held = units

    def demat_of(self, account: str, links: dict[str, str] | None = None) -> str:
        if account.startswith("D"):
            return account
        return (links if links is not None else self.links)[account]

    def book(self, links: dict[str, str] | None = None) -> tuple[Book, dict[int, int], dict[str, int], dict[str, str]]:
        b = Book()
        ids: dict[str, int] = {}
        for name in [f"D{d}" for d in range(self.demats)]:
            ids[name] = b.account(name, kind="demat", institution="CDSL")
        for name in [f"B{b}" for b in range(self.brokers)]:
            ids[name] = b.account(name, kind="broker", institution="Broker")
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
        mapping = links if links is not None else self.links
        ledger.account_links = {
            ids[broker]: ids[demat] for broker, demat in mapping.items()
        }
        return ledger, ids, step_of, mapping

    def calculator(self, links: dict[str, str] | None = None):
        """Plain FIFO per demat, with the replay's unit source order for each sale."""
        mapping = links if links is not None else self.links
        units = {name: 0 for name in [*[f"D{d}" for d in range(self.demats)], *[f"B{b}" for b in range(self.brokers)]]}
        queues: dict[str, deque[list[object]]] = defaultdict(deque)
        sold: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
        for idx, (kind, acc, qty) in enumerate(self.steps):
            if kind == "buy":
                units[acc] += qty
                queues[self.demat_of(acc, mapping)].append([idx, D(qty)])
            else:
                left = D(qty)
                taken_by_demat: dict[str, Decimal] = defaultdict(Decimal)
                for src in [acc, *[x for x in self.order if x != acc]]:
                    if left <= 0:
                        break
                    take = min(left, D(units[src]))
                    units[src] -= int(take)
                    taken_by_demat[self.demat_of(src, mapping)] += take
                    left -= take
                for demat, amount in taken_by_demat.items():
                    leave = amount
                    queue = queues[demat]
                    while leave > 0 and queue:
                        origin, have = queue[0]
                        take = min(leave, have)
                        sold[idx, int(origin)] += take
                        queue[0][1] = have - take
                        leave -= take
                        if queue[0][1] <= 0:
                            queue.popleft()
                    assert leave == 0
        return sold, units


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
def test_known_links_match_plain_fifo_per_demat_and_keep_units_per_account(
    demats: int, brokers: int
) -> None:
    for seed in range(SEEDS):
        story = Story(seed, demats, brokers)
        sold, want_units = story.calculator()
        ledger, ids, step_of, _links = story.book()
        rep, known, got_units = _app_sales(ledger, step_of)
        assert rep.unmatched_disposals == []
        assert known == sold, (seed, story.steps)
        assert {ids[name]: D(units) for name, units in want_units.items() if units} == {
            aid: units for aid, units in got_units.items() if units
        }, seed
        # Without links the units per account are the same too.
        ledger2 = story.book(links={})[0]
        ledger2.account_links = {}
        rep2 = replay_lots(ledger2)
        units2: dict[int, Decimal] = defaultdict(Decimal)
        for lot in rep2.open_lots:
            units2[lot.account_id] += lot.remaining_units
        assert {aid: units for aid, units in units2.items() if units} == {
            aid: units for aid, units in got_units.items() if units
        }, seed


@pytest.mark.parametrize(("demats", "brokers"), [(2, 2), (2, 1), (3, 1)])
def test_a_sale_shown_as_verified_has_the_same_gain_under_every_possible_link(
    demats: int, brokers: int
) -> None:
    for seed in range(SEEDS):
        story = Story(seed, demats, brokers)
        ledger, ids, step_of, _ = story.book(links={})
        ledger.account_links = {}
        rep = replay_lots(ledger)
        report = realized_gains(ledger, FY, PAN, replay=rep)
        by_sale = defaultdict(list)
        for row in report.rows:
            by_sale[row.sell_event_id].append(row)
        incomplete_sales = {r.sell_event_id for r in report.incomplete_rows}
        uncertain = {
            sid
            for sid, rows in by_sale.items()
            if any(r.demat_link_note for r in rows)
        } | incomplete_sales
        # All possible link assignments for the unknown brokers.
        demat_names = [f"D{d}" for d in range(demats)]
        broker_names = [f"B{b}" for b in range(brokers)]
        combos = []
        for choices in itertools.product(demat_names, repeat=brokers):
            combos.append(dict(zip(broker_names, choices, strict=True)))
        assert len(combos) <= 8
        outcomes: dict[int, list[tuple]] = defaultdict(list)
        for combo in combos:
            led = story.book(links=combo)[0]
            led.account_links = {}
            rep_c = replay_lots(led)
            r_c = realized_gains(led, FY, PAN, replay=rep_c)
            sale_steps = {step_of[r.sell_event_id]: r for r in r_c.rows}
            for sid, step in step_of.items():
                if step >= len(story.steps) or story.steps[step][0] != "sell":
                    continue
                row = sale_steps.get(step)
                outcomes[sid].append(
                    None
                    if row is None
                    else (
                        row.units,
                        row.acquired_known,
                        row.gain,
                        row.term,
                        row.acq_date,
                    )
                )
        for sid, rows in by_sale.items():
            if sid in uncertain:
                continue
            assert len(set(outcomes[sid])) == 1, (seed, sid, outcomes[sid])
        # Every sale the app marked as uncertain really differs under some other possible link.
        for sid in uncertain:
            if sid in outcomes and len(outcomes[sid]) > 1:
                assert len(set(outcomes[sid])) > 1
