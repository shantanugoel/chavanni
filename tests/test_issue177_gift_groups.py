"""Issue #177: transfers between people are matched in whole groups, by evidence.

The first tests are the six ledgers of the review of 40f717a; the expected figures are worked out
by hand. The random ones feed the matcher made-up families whose true gifts are known.
"""

from __future__ import annotations

import itertools
import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from ca_world import World
from chavanni.core import clock
from chavanni.core.analytics.family_gifts import _Matcher, _Row
from chavanni.core.analytics.returns import (
    family_gift_match,
    portfolio_cashflows,
    returns_left_out,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger

D = Decimal
TODAY = date(2026, 12, 20)
BOUGHT = date(2025, 1, 10)
PAN_C = "WWWWW1234W"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


class Family(World):
    """A bought 100 shares for 1,00,000 on 10 Jan 2025; they are worth 2,200 each today."""

    def __init__(self, root: Path, *, buys=(("2025-01-10", "100", "100000"),)) -> None:
        super().__init__(root)
        self.inst = self.instrument()
        for day, price in (("2025-01-10", "1000"), ("2026-03-10", "2000"), ("2026-12-20", "2200")):
            self.price(self.inst, price, on=day)
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) "
                "VALUES (?, 'C', 0, '2026-01-01')",
                (PAN_C,),
            )
        self.acc_c = self.account(PAN_C, "C1")
        for day, qty, amount in buys:
            self.buy(self.acc_a, self.inst, day, qty, amount)

    def out(self, acc: int, day: str, qty: str, amount: str | None = None, **detail) -> int:
        amount = str(D(qty) * 2000) if amount is None else amount
        return self.event(acc, self.inst, "TRANSFER_OUT", day, qty, amount, detail=detail)

    def credit(
        self,
        acc: int,
        day: str,
        qty: str,
        amount: str | None = None,
        bought: str = "2025-01-10",
        **detail,
    ) -> int:
        amount = str(D(qty) * 1000) if amount is None else amount
        facts = {"cost_known": True, "acquired_known": True, "original_acq_date": bought}
        return self.event(
            acc, self.inst, "TRANSFER_IN", day, qty, amount, detail={**facts, **detail}
        )

    def flows(self, units: str) -> list[tuple[date, Decimal]]:
        ledger = load_ledger(self.conn, as_of=TODAY)
        assert self.inst not in returns_left_out(ledger).xirr_ids
        return portfolio_cashflows(ledger, current_value=D(units) * 2200)

    def march(self) -> tuple[str, str, bool]:
        with self.client() as client:
            months = client.get("/api/overview").json()["monthly_cashflows"]
        month = next((m for m in months if m["month_key"] == "2026-03"), None)
        if month is None:
            return "0.00", "0.00", False
        return month["inflow"], month["outflow"], month["unclear"]


def test_a_sale_and_a_purchase_on_the_exchange_are_not_a_gift(tmp_path: Path) -> None:
    for n, (debit, credit) in enumerate(
        [
            ("Market Sale", "Market Purchase"),
            ("Market Sale", "Off Market CR"),
            ("OFF MARKET GIFT", "Market Purchase"),
            ("Off Market Dr", "IPO Allotment"),
            ("Buy Back", "Market Purchase"),
            ("ON-DR", "ON-CR"),
            ("EP-DR TD:1234 TX:5678", "OF-CR TD:99 TX:12"),
            ("OF-DR", "ON-CR"),
            ("MDR", "MCR"),
            ("OFF MARKET DR", "Corporate Action Credit"),
        ]
    ):
        w = Family(tmp_path / str(n), buys=[("2025-01-10", "200", "200000")])
        try:
            row = {"cdsl_depository_txn": True}
            w.out(w.acc_a, "2026-03-10", "100", narration=debit, **row)
            w.credit(w.acc_b, "2026-03-12", "100", "200000", "2026-03-12", narration=credit, **row)
            match = family_gift_match(load_ledger(w.conn, as_of=TODAY), TODAY)
            assert match.inside_units == {}, (debit, credit)
            assert not match.ambiguous_instruments
        finally:
            w.conn.close()


@pytest.mark.parametrize(
    ("debit", "credit"),
    [("OF-DR TD:1 TX:2", "OF-CR TD:1 TX:2"), ("OFFMKT DR", "OFFMKT CR BONUS BROKING"), ("IDT-DR", "Off Market Transfer Rights Ltd"),
     ("INTDEP-DR", "INTDEP-CR"), ("IDTDR", "IDTCR"), ("ID-DR TD:1", "INTER DEPOSITORY CREDIT")],
)  # fmt: skip
def test_an_off_market_row_is_a_gift_whatever_the_name(tmp_path: Path, debit: str, credit: str) -> None:
    w = Family(tmp_path)
    try:
        w.out(w.acc_a, "2026-03-10", "100", narration=debit, cdsl_depository_txn=True)
        w.credit(w.acc_b, "2026-03-12", "100", narration=credit, cdsl_depository_txn=True)
        assert len(family_gift_match(load_ledger(w.conn, as_of=TODAY), TODAY).inside_units) == 2
    finally:
        w.conn.close()


def test_the_purchase_date_wins_over_equal_units_of_an_outsider(tmp_path: Path) -> None:
    # A gives 100, entered as 60 + 40; the 100 of 13 March are from outside.
    w = Family(tmp_path / "lots")
    try:
        w.out(w.acc_a, "2026-03-10", "100")
        w.credit(w.acc_b, "2026-03-11", "60")
        w.credit(w.acc_b, "2026-03-11", "40")
        w.credit(w.acc_b, "2026-03-13", "100", "200000", "2026-03-13")
        assert w.flows("200") == [
            (BOUGHT, D("-100000")),
            (date(2026, 3, 13), D("-200000")),
            (TODAY, D("440000")),
        ]
        assert w.march() == ("200000.00", "0.00", False)
    finally:
        w.conn.close()
    # A gives 60 to B and 40 to C; another 40 of B are from outside.
    w = Family(tmp_path / "two")
    try:
        w.out(w.acc_a, "2026-03-10", "60")
        w.out(w.acc_a, "2026-03-10", "40")
        w.credit(w.acc_b, "2026-03-10", "60")
        w.credit(w.acc_c, "2026-03-10", "40")
        w.credit(w.acc_b, "2026-03-10", "40", "80000", "2026-03-10")
        assert w.flows("140") == [
            (BOUGHT, D("-100000")),
            (date(2026, 3, 10), D("-80000")),
            (TODAY, D("308000")),
        ]
        assert w.march() == ("80000.00", "0.00", False)
    finally:
        w.conn.close()


def test_the_order_of_credits_of_one_day_changes_nothing(tmp_path: Path) -> None:
    """Which of B's credits of 7 March fed the later debit must not depend on their entry order."""
    results = set()
    credits = [("100", "80000", "2024-01-10"), ("150", "120000", "2025-01-10"), ("60", "125558.71", "2026-03-07")]
    for n, order in enumerate(itertools.permutations(credits)):
        w = Family(tmp_path / str(n), buys=())
        try:
            w.credit(w.acc_c, "2026-03-07", "62", "129744", "2026-03-07")
            w.out(w.acc_c, "2026-03-07", "35", "70420")
            w.out(w.acc_c, "2026-03-07", "25", "50300")
            for units, cost, bought in order:
                w.credit(w.acc_b, "2026-03-07", units, cost, bought)
            w.out(w.acc_b, "2026-03-08", "62", "124868")
            w.credit(w.acc_c, "2026-03-13", "30", "24000", "2024-01-10")
            w.credit(w.acc_c, "2026-03-13", "32", "25600", "2024-01-10")
            ledger = load_ledger(w.conn, as_of=TODAY)
            unknown = w.inst in returns_left_out(ledger).xirr_ids
            results.add((unknown, None if unknown else tuple(w.flows("312")), w.march()))
        finally:
            w.conn.close()
    assert len(results) == 1, results
    ((unknown, flows, _march),) = results
    right = (
        (date(2024, 1, 10), D("-80000")),
        (date(2025, 1, 10), D("-120000")),
        (date(2026, 3, 7), D("-129744")),
        (TODAY, D("686400")),
    )
    assert unknown or flows == right


@pytest.mark.parametrize("first", ["210000", "200000", "0"])
def test_the_order_of_two_debits_of_one_day_changes_nothing(tmp_path: Path, first: str) -> None:
    buys = [("2023-01-10", "100", "100000"), ("2024-01-10", "100", "150000")]
    other = "200000" if first == "210000" else "210000"
    results = []
    for n, amounts in enumerate([(first, other), (other, first)]):
        w = Family(tmp_path / str(n), buys=buys)
        try:
            for amount in amounts:
                w.out(w.acc_a, "2026-03-10", "100", amount)
            w.credit(w.acc_b, "2026-03-10", "100", "100000", "2023-01-10")
            ledger = load_ledger(w.conn, as_of=TODAY)
            match = family_gift_match(ledger, TODAY)
            assert len(match.unclear_event_ids) == 3 and not match.inside_units
            assert w.inst in returns_left_out(ledger).xirr_ids
            results.append(w.march())
        finally:
            w.conn.close()
    assert results == [("0.00", "0.00", True)] * 2


def test_a_bonus_after_the_gift_has_no_effect_on_the_match(tmp_path: Path) -> None:
    w = Family(tmp_path)
    try:
        w.out(w.acc_a, "2026-03-10", "100")
        w.credit(w.acc_b, "2026-03-10", "51")
        w.credit(w.acc_b, "2026-03-10", "49")
        w.action(w.inst, "BONUS", "2026-09-10", "1", "2")
        assert w.flows("149") == [(BOUGHT, D("-100000")), (TODAY, D("327800"))]
        assert w.march() == ("0.00", "0.00", False)
    finally:
        w.conn.close()


def test_rows_that_name_each_other_belong_together(tmp_path: Path) -> None:
    w = Family(tmp_path)
    try:
        a, b = "1208160000000001", "1208160000000002"
        with write_tx(w.conn):
            w.conn.execute("UPDATE accounts SET external_id = ? WHERE id = ?", (a, w.acc_a))
            w.conn.execute("UPDATE accounts SET external_id = ? WHERE id = ?", (b, w.acc_b))
        w.out(w.acc_a, "2026-03-10", "100", counter_bo_id=b)
        w.credit(w.acc_b, "2026-03-11", "100", "200000", "2026-03-11")
        w.credit(w.acc_b, "2026-03-15", "100", counter_bo_id=a)
        assert w.flows("200") == [
            (BOUGHT, D("-100000")),
            (date(2026, 3, 11), D("-200000")),
            (TODAY, D("440000")),
        ]
        assert w.march() == ("200000.00", "0.00", False)
    finally:
        w.conn.close()


@pytest.mark.parametrize("outsider", [False, True])
def test_a_gift_in_lots_that_is_passed_on_stays_inside(tmp_path: Path, outsider: bool) -> None:
    w = Family(
        tmp_path, buys=[("2025-01-10", "60", "60000"), ("2025-06-10", "40", "40000")]
    )
    try:
        w.out(w.acc_a, "2026-03-10", "60")
        w.out(w.acc_a, "2026-03-10", "40")
        w.credit(w.acc_b, "2026-03-12", "100")
        w.out(w.acc_b, "2026-03-12", "100")
        w.credit(w.acc_c, "2026-03-12", "60")
        w.credit(w.acc_c, "2026-03-12", "40")
        if outsider:
            w.credit(w.acc_c, "2026-03-13", "50", "100000", "2026-03-13")
        ledger = load_ledger(w.conn, as_of=TODAY)
        flows = [f for f in portfolio_cashflows(ledger, current_value=D("1")) if f[0].year == 2026]
        assert flows == [
            *([(date(2026, 3, 13), D("-100000"))] if outsider else []),
            (TODAY, D("1")),
        ]
        assert w.march() == ("100000.00" if outsider else "0.00", "0.00", False)
    finally:
        w.conn.close()


@pytest.mark.parametrize("gift_to", ["b", "c"])
@pytest.mark.parametrize("dates_known", [True, False])
def test_the_purchase_date_tells_a_gift_from_an_outsider(
    tmp_path: Path, gift_to: str, dates_known: bool
) -> None:
    w = Family(tmp_path)
    try:
        receiver, other = (w.acc_b, w.acc_c) if gift_to == "b" else (w.acc_c, w.acc_b)
        w.out(w.acc_a, "2026-03-10", "100")
        w.credit(receiver, "2026-03-10", "100", bought="2025-01-10" if dates_known else "2026-03-10")
        w.credit(other, "2026-03-10", "100", "200000", "2026-03-10")
        if dates_known:
            assert w.flows("200") == [
                (BOUGHT, D("-100000")),
                (date(2026, 3, 10), D("-200000")),
                (TODAY, D("440000")),
            ]
            return
        match = family_gift_match(load_ledger(w.conn, as_of=TODAY), TODAY)
        assert match.ambiguous_instruments == {w.inst}
        assert len(match.unclear_event_ids) == 3
        assert w.march()[2] is True
    finally:
        w.conn.close()


def test_equal_credits_that_leave_the_same_flow_are_not_unclear(tmp_path: Path) -> None:
    w = Family(tmp_path)
    try:
        w.out(w.acc_a, "2026-03-10", "100")
        w.credit(w.acc_b, "2026-03-10", "100", bought="2026-03-10")
        w.credit(w.acc_c, "2026-03-10", "100", bought="2026-03-10")
        assert w.flows("200") == [
            (BOUGHT, D("-100000")),
            (date(2026, 3, 10), D("-100000")),
            (TODAY, D("440000")),
        ]
    finally:
        w.conn.close()


def test_a_bonus_belongs_to_the_holder_on_the_ex_date(tmp_path: Path) -> None:
    w = Family(tmp_path)
    try:
        w.action(w.inst, "BONUS", "2026-03-09", "1", "1", allotment="2026-03-12")
        w.out(w.acc_a, "2026-03-10", "100")
        w.credit(w.acc_b, "2026-03-13", "100")
        assert w.flows("200") == [(BOUGHT, D("-100000")), (TODAY, D("440000"))]
        assert w.march() == ("0.00", "0.00", False)
    finally:
        w.conn.close()


class _SameUnits:
    """No split or bonus in these families."""

    def on(self, row: _Row, day: date):
        return Fraction(row.quantity), Fraction(0)

    def equal(self, a: _Row, b: _Row) -> bool:
        return a.quantity == b.quantity


def _pieces(rng: random.Random, units: int) -> list[int]:
    out = []
    while units:
        piece = units if rng.random() < 0.6 else rng.randint(1, units)
        out.append(piece)
        units -= piece
    return out


def _random_family(rng: random.Random, *, named: bool) -> list[_Row]:
    """Rows of one to six gifts, each entered in one or more lots on both sides."""
    people = ["A", "B", "C", "D"][: rng.randint(2, 4)]
    number = {p: i + 1 for i, p in enumerate(people)}
    rows: list[_Row] = []

    def add(person: str, is_out: bool, day: date, units: int, other: str) -> None:
        for piece in _pieces(rng, units):
            n = len(rows)
            rows.append(
                _Row(
                    key=(day.isoformat(), person, str(piece), n),
                    event_ids=(n,),
                    is_out=is_out,
                    account_id=number[person],
                    person=person,
                    day=day,
                    quantity=Decimal(piece),
                    named_accounts=frozenset({number[other]}) if named else frozenset(),
                    bought_on=frozenset(),
                    money=(day.isoformat(), str(piece), str(rng.random())),
                )
            )

    for _ in range(rng.randint(1, 6)):
        day = date(2026, 3, 1) + timedelta(days=rng.randint(0, 40))
        giver, receiver = rng.sample(people, 2)
        units = rng.choice([100, 60, 40, rng.randint(1, 200)])
        add(giver, True, day, units, receiver)
        add(receiver, False, day + timedelta(days=rng.choice([0, 0, 1, 3])), units, giver)
    return rows


def _result(rows: list[_Row]) -> tuple[dict[int, object], set[int]]:
    matcher = _Matcher(_SameUnits())  # type: ignore[arg-type]
    matcher.run(list(rows))
    return (
        {r.event_ids[0]: share for r, share in matcher.inside.items()},
        {r.event_ids[0] for r in matcher.unclear},
    )


def _rows(*specs: tuple[str, bool, int, int]) -> list[_Row]:
    """(person, sent?, day of March, units): nothing but the units tells the rows apart."""
    return [
        _Row(
            key=(n,),
            event_ids=(n,),
            is_out=is_out,
            account_id=ord(person),
            person=person,
            day=date(2026, 3, day),
            quantity=Decimal(units),
            named_accounts=frozenset(),
            bought_on=frozenset(),
            money=(n,),
        )
        for n, (person, is_out, day, units) in enumerate(specs)
    ]


@pytest.mark.parametrize(
    "rows",
    [
        # 100 arrive as one row and as 60 + 40: either can be the gift.
        _rows(("A", True, 10, 100), ("B", False, 11, 60), ("B", False, 11, 40), ("B", False, 13, 100)),
        # 60 + 40 arrive at B, but the 40 can also have gone to C.
        _rows(("A", True, 10, 60), ("A", True, 10, 40), ("B", False, 10, 60), ("B", False, 10, 40), ("C", False, 10, 40)),
        # The 3 received can be the 3 sent in one row or the 2 + 1 sent later.
        _rows(("A", True, 15, 3), ("A", True, 20, 2), ("A", True, 20, 1), ("B", False, 19, 3)),
    ],
)  # fmt: skip
def test_lots_and_single_rows_of_the_same_size_are_unclear(rows: list[_Row]) -> None:
    inside, unclear = _result(rows)
    assert inside == {}
    assert unclear == {r.event_ids[0] for r in rows}


@pytest.mark.parametrize("named", [False, True])
def test_random_gifts_inside_the_family_leave_no_flow(named: bool) -> None:
    rng = random.Random(177 + named)
    for _ in range(400):
        rows = _random_family(rng, named=named)
        inside, unclear = _result(rows)
        assert not unclear
        assert inside == {r.event_ids[0]: 1 for r in rows}


def test_the_result_does_not_depend_on_the_order_of_rows() -> None:
    rng = random.Random(1770)
    for _ in range(150):
        rows = [r for r in _random_family(rng, named=False) if rng.random() < 0.8]  # some rows are missing
        expected = _result(rows)
        for _again in range(3):
            rng.shuffle(rows)
            assert _result(rows) == expected
