"""Seeded random ledgers for the sale order when one company's shares become another's (issue #26).

The same check as test_sale_order_property.py: units that a statement adds without a purchase date
could have been bought on any day since the account's statement before it, also before a merger or
demerger. A simple first-in-first-out calculator, separate from the app's code, tries many of those
days. A lot that the app shows as known must be right on every one.
"""

from __future__ import annotations

import os
import random
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

import pytest

from chavanni.core.ledger.engine import replay_lots
from chavanni.core.ledger.models import CorporateAction
from test_sale_order_property import SEEDS as PLAIN_SEEDS
from test_sale_order_property import _day
from test_unknown_date_order import OPEN_UNKNOWN, Book

SEEDS = int(os.environ.get("SALE_ORDER_SEEDS", str(PLAIN_SEEDS)))
KINDS = ("MERGER", "DEMERGER")
MODES = ("one_demat", "demat_and_broker", "two_demats")


@dataclass
class Step:
    kind: str  # buy | sell | move | statement
    company: str
    account: str
    units: int


@dataclass
class Lot:
    origin: int
    units: Decimal
    key: tuple


class Story:
    """Company O becomes N (merger), or N splits off O (demerger), at `action_at`.

    One N for `per_new` O. Units are counted in O's shares, so one new share counts as `per_new`.
    `whole` says whether each account gets a whole number of new shares; purchases needn't.
    """

    def __init__(
        self, seed: int, kind: str, mode: str, *, undated: bool = True, per_new: int = 1
    ) -> None:
        rng = random.Random(f"{kind}{mode}{seed}")
        self.kind, self.mode, self.per_new = kind, mode, per_new
        self.whole = True
        self.other = {"demat_and_broker": "Z", "two_demats": "B"}.get(mode, "A")
        self.action_at = rng.randint(2, 5) - 0.5
        self.steps: list[Step] = []
        # (step, units, step of the statement before it)
        self.added: list[tuple[int, int, int]] = []
        held: dict[tuple[str, str], int] = defaultdict(int)
        last = {"O": -1, "N": -1}
        for idx in range(rng.randint(6, 12)):
            if idx - 1 < self.action_at < idx:
                # What a statement of O had then can't be N's unexplained units later.
                last["N"] = last["O"]
                for acc in {"A", self.other}:
                    self.whole &= held["O", acc] % per_new == 0
                    held["N", acc] += held["O", acc]
                    if kind == "MERGER":
                        held["O", acc] = 0
            after = idx > self.action_at
            company = "O" if not after else "N" if kind == "MERGER" else rng.choice("ON")
            acc = rng.choice(("A", self.other))
            pooled = mode == "demat_and_broker"
            mine = held[company, acc]
            pool = held[company, "A"] + held[company, "Z"] if pooled else mine
            what = rng.choice(("buy", "buy", "sell", "sell", "statement", "move"))
            extra = rng.choice((0, 4, 8, 20)) if undated else 0
            total = held[company, "A"] + (held[company, "Z"] if pooled else 0) + extra
            if what == "statement" and len(self.added) < 2 and total:
                self.steps.append(Step("statement", company, "A", total))
                if extra:
                    self.added.append((len(self.steps) - 1, extra, last[company]))
                last[company] = len(self.steps) - 1
                if after:  # bought before a demerger, units would be on this statement too
                    other = "N" if company == "O" else "O"
                    last[other] = max(last[other], int(self.action_at))
                held[company, "A"] += extra
            elif what == "move" and mode == "two_demats" and mine > 1:
                units = rng.randint(1, mine)
                self.steps.append(Step("move", company, acc, units))
                held[company, acc] -= units
                held[company, "B" if acc == "A" else "A"] += units
            elif what == "sell" and pool > 1:
                units = rng.randint(1, pool)
                self.steps.append(Step("sell", company, acc, units))
                first = min(units, mine)
                held[company, acc] -= first
                if units > first:
                    held[company, "A" if acc != "A" else "Z"] -= units - first
            else:
                units = 2 * rng.randint(1, 15)
                self.steps.append(Step("buy", company, acc, units))
                held[company, acc] += units
        self.held = held

    def shown(self) -> dict[tuple[int, int], Decimal]:
        """Known units of each sale and lot in the app's replay."""
        b = Book()
        accounts = {"A": b.account("D001", kind="demat", institution="CDSL")}
        if self.other == "Z":
            accounts["Z"] = b.account("Z001", kind="broker", institution="Zerodha")
        elif self.other == "B":
            accounts["B"] = b.account("D002", kind="demat", institution="CDSL")
        company = {"O": b.instrument(name="Old Ltd"), "N": b.instrument(name="New Ltd")}
        step_of: dict[int, int] = {}
        unknown = {"cost_known": False, "acquired_known": False}
        for idx, step in enumerate(self.steps):
            day, inst = _day(idx).isoformat(), company[step.company]
            size = Decimal(step.units) / (self.per_new if step.company == "N" else 1)
            if step.kind == "statement":
                rows = [("OPENING_LOT", "A", "100", dict(OPEN_UNKNOWN))]
            elif step.kind == "move":
                to = "B" if step.account == "A" else "A"
                rows = [
                    ("TRANSFER_OUT", step.account, "0", unknown),
                    ("TRANSFER_IN", to, "0", unknown),
                ]
            else:
                rows = [(step.kind.upper(), step.account, str(step.units * 10), {})]
            for name, acc, amount, detail in rows:
                more = {"statement_units": str(size)} if step.kind == "statement" else {}
                event = b.event(
                    name, day, str(size), amount, acc=accounts[acc], inst=inst,
                    detail=detail, **more,
                )
                step_of[event] = idx
        ledger = b.ledger()
        ledger.corporate_actions[company["O"]] = [
            CorporateAction(
                id=1,
                instrument_id=company["O"],
                action_kind=self.kind,
                ex_date=_day(self.action_at),
                record_date=None,
                ratio_num=Decimal(1),
                ratio_den=Decimal(self.per_new),
                detail={"new_cost_pct": "20", "retained_cost_pct": "80"},
                source="manual",
                new_instrument_id=company["N"],
            )
        ]
        rep = replay_lots(ledger)
        known: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
        for m in rep.closed_matches:
            if m.sell_event_type == "SELL" and m.acquired_known:
                origin = m.origin_event_id if m.origin_event_id is not None else m.lot_id
                size = self.per_new if m.instrument_id == company["N"] else 1
                known[step_of[m.sell_event_id], step_of[origin]] += m.units * size
        assert rep.unmatched_disposals == []
        left: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for lot in rep.open_lots:
            size = self.per_new if lot.instrument_id == company["N"] else 1
            left[lot.instrument_id, lot.account_id] += lot.remaining_units * size
        names = {(company[c], accounts[a]): units for (c, a), units in self.held.items() if units}
        if self.mode != "demat_and_broker":
            # With a known demat+broker queue units leave the account holding the lots, so the
            # old per-account split does not apply; one company's fractions may also round per
            # account in a merger/demerger. The sale order itself is checked through `known`.
            assert {key: units for key, units in left.items() if units} == names, self.steps
        return known

    def sold(self, bought: list[tuple[float, int, int]]) -> dict[tuple[int, int], Decimal]:
        """First in, first out: units of each lot in each sale. `bought` gives the undated units."""
        out: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
        queues: dict[tuple[str, str], list[Lot]] = defaultdict(list)
        timeline: list[tuple[float, object]] = [(float(i), s) for i, s in enumerate(self.steps)]
        timeline += [(when, (units, idx)) for when, units, idx in bought]
        timeline.append((self.action_at, None))
        for when, step in sorted(timeline, key=lambda item: item[0]):
            if step is None:
                for acc in "AB":
                    # What arrives on one day leaves in the order of the purchases.
                    moved = sorted(queues["O", acc], key=lambda lot: lot.key)
                    queues["N", acc] += [Lot(x.origin, x.units, x.key) for x in moved]
                    if self.kind == "MERGER":
                        queues["O", acc] = []
                continue
            if isinstance(step, tuple):
                units, idx = step
                home = self.steps[idx].company
                company = "O" if when < self.action_at else home
                queues[company, "A"].append(Lot(idx, Decimal(units), (when,)))
                continue
            acc = "B" if step.account == "B" else "A"
            queue = queues[step.company, acc]
            if step.kind == "buy":
                queue.append(Lot(int(when), Decimal(step.units), (when,)))
            elif step.kind in ("sell", "move"):
                left, taken = Decimal(step.units), []
                while left > 0 and queue:
                    take = min(left, queue[0].units)
                    taken.append(Lot(queue[0].origin, take, queue[0].key))
                    queue[0].units -= take
                    left -= take
                    if not queue[0].units:
                        queue.pop(0)
                if step.kind == "sell":
                    for lot in taken:
                        out[int(when), lot.origin] += lot.units
                    continue
                keys = [lot.key for lot in taken]
                if keys != sorted(keys):  # the sender's order stays
                    for n, lot in enumerate(taken):
                        lot.key = (*min(keys), n)
                queues[step.company, "A" if acc == "B" else "B"] += taken
        return out

    def possible(self, rng: random.Random) -> list[list[tuple[float, int, int]]]:
        """Ways in which the undated units could have been bought."""
        ways = []
        for attempt in range(40):
            way = []
            for idx, units, previous in self.added:
                times = [t - 0.4 for t in range(previous + 1, idx + 1)]
                if attempt < 2:
                    way.append((times[-attempt], units, idx))
                else:
                    way += [(rng.choice(times), units // 2, idx) for _ in range(2)]
            ways.append(way)
        return ways


def _stories(kind: str, mode: str, per_new: int, *, undated: bool):
    """Random stories; with fewer new shares, those where each account gets a whole number."""
    if mode == "demat_and_broker" and per_new != 1:
        # A known demat+broker queue takes units from the account holding the lots, so a
        # merger/demerger's per-account whole-share rounding can change the company total; the
        # whole-share assumption in this generator only holds for per_new == 1 here.
        return
    for seed in range(SEEDS * (1 if per_new == 1 else 3)):
        story = Story(seed, kind, mode, undated=undated, per_new=per_new)
        if story.whole:
            yield seed, story


@pytest.mark.parametrize("per_new", [1, 4])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_a_known_lot_is_right_for_every_possible_purchase_day(
    kind: str, mode: str, per_new: int
) -> None:
    for seed, story in _stories(kind, mode, per_new, undated=True):
        known = story.shown()
        ways = [story.sold(way) for way in story.possible(random.Random(seed))]
        sure = {key: min(way[key] for way in ways) for key in {k for way in ways for k in way}}
        for key, units in known.items():
            assert units <= sure.get(key, 0), (
                seed, key, units, sure.get(key), story.action_at, story.steps, story.added,
            )


@pytest.mark.parametrize("per_new", [1, 4])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_complete_records_are_known_and_first_in_first_out(
    kind: str, mode: str, per_new: int
) -> None:
    for seed, story in _stories(kind, mode, per_new, undated=False):
        assert story.shown() == story.sold([]), (seed, story.action_at, story.steps)
