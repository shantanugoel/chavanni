"""Seeded random ledgers for the sale order rule of issue #129.

Units that a statement adds without a purchase date could have been bought on any day since the
account's statement before it. A simple first-in-first-out calculator, separate from the app's
code, tries many of those days. A lot that the app shows as known must be right on every one.
"""

from __future__ import annotations

import os
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pytest

from chavanni.core.ledger.engine import replay_lots
from test_unknown_date_order import OPEN_UNKNOWN, Book

SEEDS = int(os.environ.get("SALE_ORDER_SEEDS", "150"))
START = date(2023, 1, 2)
MODES = ("one_demat", "demat_and_broker", "own_moves", "moves_both_ways")


def _day(step: float) -> date:
    return START + timedelta(days=int(step * 10))


class Story:
    """The steps of one ledger: ("buy", account, units), ("sell", …), ("move", …) and so on."""

    def __init__(self, seed: int, mode: str, *, undated: bool = True) -> None:
        rng = random.Random(f"{mode}{seed}")
        self.mode = mode
        self.steps: list[tuple[str, str, int]] = []
        self.added: list[tuple[int, int, int]] = []  # (step, units, step of the statement before)
        other = {"one_demat": "A", "demat_and_broker": "Z"}.get(mode, "B")
        two_demats = other == "B"
        held = {"A": 0, other: 0}
        split_at = rng.choice((None, rng.randint(2, 10))) if not two_demats else None
        last_statement = -1
        for idx in range(rng.randint(5, 12)):
            acc = rng.choice(("A", other))
            # One demat and one broker are one demat account.
            pool = sum(held.values()) if mode == "demat_and_broker" else held[acc]
            kind = rng.choice(("buy", "buy", "sell", "sell", "statement", "move"))
            if mode == "moves_both_ways" and rng.random() < 0.4:
                kind = "move"
            if idx == split_at:
                self.steps.append(("split", "A", 2))
                held = {key: units * 2 for key, units in held.items()}
                continue
            if kind == "statement" and len(self.added) < 2:
                units = rng.choice((0, 4, 8, 20)) if undated else 0
                total = sum(held.values()) if mode == "demat_and_broker" else held["A"]
                if total + units == 0:
                    continue
                self.steps.append(("statement", "A", total + units))
                if units:
                    self.added.append((len(self.steps) - 1, units, last_statement))
                last_statement = len(self.steps) - 1
                held["A"] += units
            elif kind == "move" and two_demats and held[sender := self._sender(acc)] > 1:
                units = rng.randint(1, held[sender])
                self.steps.append(("move", sender, units))
                held[sender] -= units
                held["B" if sender == "A" else "A"] += units
            elif kind == "sell" and pool > 1:
                units = rng.randint(1, pool)
                self.steps.append(("sell", acc, units))
                first = min(units, held[acc])
                held[acc] -= first
                if units > first:
                    held["A" if acc != "A" else other] -= units - first
            else:
                units = 2 * rng.randint(1, 15)
                self.steps.append(("buy", acc, units))
                held[acc] += units
        self.held = sum(held.values())

    def _sender(self, account: str) -> str:
        return account if self.mode == "moves_both_ways" else "A"

    def book(self, entered: dict[int, date] | None = None) -> tuple[Book, dict[int, int]]:
        """The app's ledger, and the step of every event."""
        b = Book()
        accounts = {"A": b.account("D001", kind="demat", institution="CDSL")}
        if self.mode == "demat_and_broker":
            accounts["Z"] = b.account("Z001", kind="broker", institution="Zerodha")
        if self.mode in ("own_moves", "moves_both_ways"):
            accounts["B"] = b.account("D002", kind="demat", institution="CDSL")
        inst = b.instrument()
        step_of: dict[int, int] = {}
        for idx, (kind, acc, units) in enumerate(self.steps):
            day, aid = _day(idx).isoformat(), accounts[acc]
            if kind == "split":
                b.action(inst, "SPLIT", day, "2", "1")
            elif kind == "statement":
                detail = dict(OPEN_UNKNOWN)
                if entered and idx in entered:
                    detail |= {
                        "cost_known": True,
                        "acquired_known": True,
                        "original_acq_date": entered[idx].isoformat(),
                        "cost_entered_by_user": True,
                        "entered_for_units": str({i: u for i, u, _p in self.added}[idx]),
                    }
                event = b.event(
                    "OPENING_LOT", day, str(units), "100", acc=aid, inst=inst, detail=detail,
                    statement_units=str(units),
                )
                step_of[event] = idx
            elif kind == "move":
                other = "B" if acc == "A" else "A"
                for name, to in (("TRANSFER_OUT", acc), ("TRANSFER_IN", other)):
                    event = b.event(
                        name, day, str(units), "0", acc=accounts[to], inst=inst,
                        detail={"cost_known": False, "acquired_known": False},
                    )
                    step_of[event] = idx
            else:
                event = b.event(
                    kind.upper(), day, str(units), str(units * 10), acc=aid, inst=inst, price="10"
                )
                step_of[event] = idx
        return b, step_of

    def sold(self, bought: list[tuple[float, int, int]]) -> dict[tuple[int, int], Decimal]:
        """First in, first out: units of each lot in each sale.

        `bought` gives the undated units: (time, units, step of the statement that added them).
        """
        out: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
        queues: dict[str, list[list]] = {"A": [], "B": []}
        timeline = [(float(idx), step) for idx, step in enumerate(self.steps)]
        timeline += [(when, ("old", "A", (units, idx))) for when, units, idx in bought]
        for when, (kind, acc, units) in sorted(timeline, key=lambda item: item[0]):
            queue = queues["B" if acc == "B" else "A"]
            if kind == "split":
                for q in queues.values():
                    for lot in q:
                        lot[1] *= 2
            elif kind == "buy":
                queue.append([int(when), Decimal(units)])
            elif kind == "old":
                queue.append([units[1], Decimal(units[0])])
            elif kind in ("sell", "move"):
                left = Decimal(units)
                while left > 0 and queue:
                    take = min(left, queue[0][1])
                    if kind == "sell":
                        out[int(when), queue[0][0]] += take
                    else:
                        queues["A" if acc == "B" else "B"].append([queue[0][0], take])
                    queue[0][1] -= take
                    left -= take
                    if not queue[0][1]:
                        queue.pop(0)
        return out

    def units_at(self, when: float, idx: int, units: int) -> int:
        """The units that step `idx` added, counted at an earlier time."""
        split = next((i for i, step in enumerate(self.steps) if step[0] == "split"), None)
        return units // 2 if split is not None and when < split < idx else units

    def possible(self, rng: random.Random) -> list[list[tuple[float, int, int]]]:
        """Ways in which the undated units could have been bought."""

        def buy(units: int, when: float, idx: int) -> tuple[float, int, int]:
            return (when, self.units_at(when, idx, units), idx)

        ways = []
        for attempt in range(40):
            way = []
            for idx, units, previous in self.added:
                times = [t - 0.5 for t in range(previous + 1, idx + 1)]
                if attempt == 0:
                    way.append(buy(units, times[0], idx))
                elif attempt == 1:
                    way.append(buy(units, times[-1], idx))
                else:
                    way += [buy(units // 2, rng.choice(times), idx) for _ in range(2)]
            ways.append(way)
        return ways


def _shown(story: Story, entered: dict[int, date] | None = None):
    """(known units, all units) of each sale and lot in the app's replay."""
    book, step_of = story.book(entered)
    rep = replay_lots(book.ledger())
    known: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    total: dict[int, Decimal] = defaultdict(Decimal)
    for m in rep.closed_matches:
        if m.sell_event_type != "SELL":
            continue
        sale = step_of[m.sell_event_id]
        total[sale] += m.units
        if m.acquired_known:
            origin = m.origin_event_id if m.origin_event_id is not None else m.lot_id
            known[sale, step_of[origin]] += m.units
    assert rep.unmatched_disposals == []
    assert sum(lot.remaining_units for lot in rep.open_lots) == story.held
    assert total == {
        idx: units for idx, (kind, _acc, units) in enumerate(story.steps) if kind == "sell"
    }
    return known


@pytest.mark.parametrize("mode", MODES)
def test_a_known_lot_is_right_for_every_possible_purchase_day(mode: str) -> None:
    for seed in range(SEEDS):
        story = Story(seed, mode)
        known = _shown(story)
        ways = [story.sold(way) for way in story.possible(random.Random(seed))]
        sure = {key: min(way[key] for way in ways) for key in {k for way in ways for k in way}}
        for key, units in known.items():
            assert units <= sure.get(key, 0), (seed, key, units, sure.get(key), story.steps)


@pytest.mark.parametrize("mode", MODES)
def test_complete_records_are_known_and_first_in_first_out(mode: str) -> None:
    for seed in range(SEEDS):
        story = Story(seed, mode, undated=False)
        assert _shown(story) == story.sold([]), (seed, story.steps)


@pytest.mark.parametrize("mode", MODES)
def test_an_entered_date_before_every_sale_gives_the_lots_of_that_date(mode: str) -> None:
    checked = 0
    for seed in range(SEEDS):
        story = Story(seed, mode)
        first_out = next(
            (i for i, s in enumerate(story.steps) if s[0] in ("sell", "move", "split")), 99
        )
        if not story.added or story.added[-1][0] > first_out:
            continue
        checked += 1
        idx, units, previous = story.added[-1]
        way = [(i - 0.5, u, i) for i, u, _p in story.added[:-1]]
        for when in (previous + 0.5, idx - 0.5):
            entered = {i: _day(i) - timedelta(days=5) for i, _u, _p in story.added}
            entered[idx] = _day(when)
            assert _shown(story, entered) == story.sold([*way, (when, units, idx)]), (
                seed, when, story.steps,
            )
    assert checked >= min(SEEDS, 150) // 15


@pytest.mark.parametrize("mode", MODES)
def test_any_entered_date_shows_no_wrong_lot(mode: str) -> None:
    """Also when the records have sales, moves or a split between that date and the statement."""
    for seed in range(SEEDS):
        story, rng = Story(seed, mode), random.Random(seed)
        entered, way = {}, []
        for idx, units, previous in story.added:
            when = rng.choice([t + 0.5 for t in range(previous, idx)])
            entered[idx] = _day(when)
            way.append((when, story.units_at(when, idx, units), idx))
        known, right = _shown(story, entered), story.sold(way)
        for key, units in known.items():
            assert units <= right.get(key, 0), (seed, key, units, right, entered, story.steps)
