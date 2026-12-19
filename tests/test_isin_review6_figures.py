"""Every purchase keeps its own cost and date through a merger or demerger (PR #149).

A reviewer found that each purchase was rounded to whole new shares, so small purchases vanished
into others. Only the account as a whole is credited in whole shares. Figures worked out by hand.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ca_world import PAN_A, World, bump_far_ids
from chavanni.core import clock
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.rounding import to_paisa
from chavanni.core.tax.gains import realized_gains
from test_isin_review3_fixes import _holdings

D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


@pytest.fixture
def world(tmp_path: Path):
    w = bump_far_ids(World(tmp_path))
    w.old = w.instrument(name="OLD Ltd", isin="INE000A01011")
    w.new = w.instrument(name="NEW Ltd", isin="INE000A01029")
    yield w
    w.conn.close()


def _act(w: World, kind: str, num: str, den: str, day: str = "2023-06-01") -> None:
    cost = {} if kind == "MERGER" else {"new_cost_pct": "50"}
    create_action(
        w.conn,
        parse_draft(
            instrument_id=w.old,
            action_kind=kind,
            ex_date=day,
            ratio_num=num,
            ratio_den=den,
            new_instrument_id=w.new,
            **cost,
        ),
    )


def _sums(rows) -> dict[str, tuple[Decimal, Decimal, Decimal]]:
    out: dict[str, tuple[Decimal, Decimal, Decimal]] = {}
    for r in rows:
        units, cost, gain = out.get(r.term, (D(0), D(0), D(0)))
        out[r.term] = (units + r.units, cost + r.cost_of_acquisition, gain + r.gain)
    return out


@pytest.mark.parametrize(("kind", "share"), [("MERGER", D(1)), ("DEMERGER", D("0.5"))])
def test_small_purchases_keep_their_cost_and_holding_period(
    world: World, kind: str, share: Decimal
) -> None:
    for month in range(1, 6):
        world.buy(world.acc_a, world.old, f"2020-0{month}-10", "1", "100")
    for day in range(10, 15):
        world.buy(world.acc_a, world.old, f"2023-05-{day}", "1", "1000")
    _act(world, kind, "1", "2")
    world.sell(world.acc_a, world.new, "2023-09-01", "5", "5000")
    led, rep, _held = _holdings(world)
    rows = [r for r in realized_gains(led, "2023-24", PAN_A, rep).rows if r.instrument_id == world.new]
    assert _sums(rows) == {
        "LTCG": (D("2.5"), 500 * share, 2500 - 500 * share),
        "STCG": (D("2.5"), 5000 * share, 2500 - 5000 * share),
    }


def test_one_purchase_moved_in_two_goes_keeps_its_cost_per_share(world: World) -> None:
    other = world.account(PAN_A, "A2")
    world.buy(world.acc_a, world.old, "2020-01-10", "6", "6000")
    for day in ("2023-02-01", "2023-03-01"):
        world.event(world.acc_a, world.old, "TRANSFER_OUT", day, "3", "0")
        world.event(other, world.old, "TRANSFER_IN", day, "3", "0")
    _act(world, "MERGER", "1", "2")
    world.sell(other, world.new, "2023-09-01", "1", "3000")
    led, rep, _held = _holdings(world)
    rows = realized_gains(led, "2023-24", PAN_A, rep).rows
    assert _sums(rows) == {"LTCG": (D(1), D(2000), D(1000))}


def test_monthly_purchases_keep_their_cost_per_share(world: World) -> None:
    for month in range(1, 10):
        world.buy(world.acc_a, world.old, f"2020-0{month}-10", "1", "1000")
    _act(world, "MERGER", "42", "25")
    for day in ("2023-09-01", "2023-09-04"):
        world.sell(world.acc_a, world.new, day, "1", "1000")
    led, rep, held = _holdings(world)
    rows = realized_gains(led, "2023-24", PAN_A, rep).rows
    assert _sums(rows) == {"LTCG": (D(2), D(1200), D(800))}
    assert held[world.new].units == 13
    assert to_paisa(held[world.new].cost_basis) == 7800


@pytest.mark.parametrize("kind", ["MERGER", "DEMERGER"])
def test_a_share_of_unknown_cost_stays_unknown(world: World, kind: str) -> None:
    world.buy(world.acc_a, world.old, "2020-01-10", "99", "9900")
    world.event(world.acc_a, world.old, "TRANSFER_IN", "2021-01-10", "1", "0")
    _act(world, kind, "1", "10")
    _led, rep, _held = _holdings(world)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == world.new]
    assert {lot.cost_known: lot.remaining_units for lot in lots} == {
        True: D("9.9"),
        False: D("0.1"),
    }
    world.sell(world.acc_a, world.new, "2023-09-01", "10", "20000")
    led, rep, _held = _holdings(world)
    result = realized_gains(led, "2023-24", PAN_A, rep)
    assert sum(r.units for r in result.rows) == D("9.9")
    assert [r.units for r in result.incomplete_rows] == [D("0.1")]


@pytest.mark.parametrize("transfers_first", [False, True])
def test_the_gain_does_not_depend_on_the_order_of_import(
    world: World, transfers_first: bool
) -> None:
    other = world.account(PAN_A, "A2")

    def transfers() -> None:
        world.event(other, world.old, "TRANSFER_OUT", "2023-02-01", "7", "0")
        world.event(world.acc_a, world.old, "TRANSFER_IN", "2023-02-01", "7", "0")
        world.event(world.acc_a, world.old, "TRANSFER_OUT", "2023-03-01", "7", "0")
        world.event(other, world.old, "TRANSFER_IN", "2023-03-01", "7", "0")

    if transfers_first:
        transfers()
    world.buy(other, world.old, "2020-01-10", "70", "70000")
    if not transfers_first:
        transfers()
    _act(world, "MERGER", "3", "2")
    world.sell(other, world.new, "2023-09-01", "40", "40000")
    led, rep, _held = _holdings(world)
    rows = realized_gains(led, "2023-24", PAN_A, rep).rows
    units, cost, gain = _sums(rows)["LTCG"]
    assert units == 40
    assert abs(cost - D("26666.67")) <= D("0.01") and abs(gain - D("13333.33")) <= D("0.01")


def test_units_of_the_account_stay_whole_when_the_purchases_do_not_divide(world: World) -> None:
    for month, units in enumerate(("7", "11", "15"), start=1):
        world.buy(world.acc_a, world.old, f"2020-0{month}-10", units, units + "00")
    _act(world, "MERGER", "3", "7")  # 33 x 3 / 7 = 14.14
    _led, rep, held = _holdings(world)
    lots = [lot for lot in rep.open_lots if lot.remaining_units]
    assert (held[world.new].units, held[world.new].cost_basis) == (D(14), D(3300))
    assert [lot.remaining_cost for lot in sorted(lots, key=lambda lot: lot.acq_date)] == [
        D(700),
        D(1100),
        D(1500),
    ]
