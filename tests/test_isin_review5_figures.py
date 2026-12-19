"""Rows around the day a merger or a split with a new ISIN takes effect (PR #149, G1 to G6).

Figures worked out by hand from docs/tax-rules.md, decisions 4 and 5. Mergers give 1 new share for
2 old ones on 3 Jun 2025 unless a test says otherwise.
"""

from __future__ import annotations

import itertools
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ca_world import PAN_A, World, bump_far_ids
from chavanni.core import clock
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.engine import compute_reconcile, compute_unmatched_sales
from chavanni.core.tax.gains import realized_gains
from test_import_undo_shared_rows import zerodha
from test_isin_review3_fixes import _cdsl, _demat, _holdings, _import

D = Decimal
OLD, NEW = "INE000A01011", "INE000A01029"
DEMAT_1, DEMAT_2 = "1208160011111111", "1208160022222222"
DAY = "2025-06-03"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


@pytest.fixture
def world(tmp_path: Path):
    w = bump_far_ids(World(tmp_path))
    w.old = w.instrument(name="OLD Ltd", isin=OLD)
    w.new = w.instrument(name="NEW Ltd", isin=NEW)
    yield w
    w.conn.close()


def _merge(w: World, num: str = "1", den: str = "2") -> None:
    create_action(
        w.conn,
        parse_draft(
            instrument_id=w.old,
            action_kind="MERGER",
            ex_date=DAY,
            ratio_num=num,
            ratio_den=den,
            new_instrument_id=w.new,
        ),
    )


def _split(w: World) -> None:
    for draft in (
        {"action_kind": "SPLIT", "ratio_num": "2", "ratio_den": "1"},
        {"action_kind": "ISIN_CHANGE", "new_isin": NEW, "new_instrument_id": w.new},
    ):
        create_action(w.conn, parse_draft(instrument_id=w.old, ex_date=DAY, **draft))


def _tradebook(w: World, *qty: str) -> None:
    rows = [
        ("OLD", OLD, "2020-01-10", "buy", q, str(D(10000) / sum(map(D, qty))), f"T{i}")
        for i, q in enumerate(qty)
    ]
    _import(w, zerodha(*rows), "tradebook.csv")


def _units(w: World, held, rep) -> tuple:
    old = held[w.old].units if w.old in held else D(0)
    new = held[w.new]
    return old, new.units, new.cost_basis


# --- G1: units that don't divide evenly -------------------------------------------------------


@pytest.mark.parametrize(
    ("out_day", "in_day"),
    [
        ("2025-06-01", "2025-06-03"),
        ("2025-06-02", "2025-06-04"),
        ("2025-06-03", "2025-06-03"),
        ("2025-06-03", "2025-06-05"),
        ("2025-06-05", "2025-06-07"),
    ],
)
@pytest.mark.parametrize("units", ["100", "101"])
def test_g1_own_transfer_around_the_merger_gives_whole_new_shares(
    world: World, units: str, out_day: str, in_day: str
) -> None:
    other = world.account(PAN_A, "A2")
    world.buy(world.acc_a, world.old, "2020-01-10", units, "10000")
    world.event(world.acc_a, world.old, "TRANSFER_OUT", out_day, units, "0")
    world.event(other, world.old, "TRANSFER_IN", in_day, units, "0")
    _merge(world)
    led, rep, held = _holdings(world)
    assert _units(world, held, rep) == (D(0), D(50), D(10000))
    assert {lot.account_id for lot in rep.open_lots if lot.remaining_units} == {other}
    assert not compute_unmatched_sales(led, rep)


@pytest.mark.parametrize("new_side", ["in", "out"])
@pytest.mark.parametrize("action", ["merger", "split"])
def test_g1_a_transfer_with_one_row_in_each_share_moves_the_shares_once(
    world: World, new_side: str, action: str
) -> None:
    other = world.account(PAN_A, "A2")
    world.buy(world.acc_a, world.old, "2020-01-10", "101", "10000")
    converted = "50" if action == "merger" else "202"
    out_row = (world.old, "101") if new_side == "in" else (world.new, converted)
    in_row = (world.new, converted) if new_side == "in" else (world.old, "101")
    world.event(world.acc_a, out_row[0], "TRANSFER_OUT", "2025-06-03", out_row[1], "0")
    world.event(other, in_row[0], "TRANSFER_IN", "2025-06-05", in_row[1], "0")
    (_merge if action == "merger" else _split)(world)
    led, rep, held = _holdings(world)
    assert (held[world.new].units, held[world.new].cost_basis) == (D(converted), D(10000))
    assert {lot.account_id for lot in rep.open_lots if lot.remaining_units} == {other}
    assert not compute_unmatched_sales(led, rep)


def test_g1_gift_of_every_old_share_after_the_merger_leaves_nothing(world: World) -> None:
    world.buy(world.acc_a, world.old, "2020-01-10", "101", "10000")
    world.event(world.acc_a, world.old, "TRANSFER_OUT", "2025-06-04", "101", "0")
    _merge(world)
    led, rep, held = _holdings(world)
    assert not any(lot.remaining_units for lot in rep.open_lots)
    assert not compute_unmatched_sales(led, rep)


def test_a_statement_of_the_day_before_comes_before_rows_printed_later(world: World) -> None:
    """The transfer of 3 June is not in the balance of 2 June."""
    other = _demat(world, DEMAT_2)
    mine = _demat(world, DEMAT_1)
    world.buy(mine, world.old, "2020-01-10", "100", "10000")
    opening = {"opening_balance_only": True, "demat_opening_balance": True}
    world.event(mine, world.old, "OPENING_LOT", "2025-06-02", "100", "0", detail=opening)
    world.event(mine, world.old, "TRANSFER_OUT", "2025-06-03", "100", "0")
    world.event(other, world.old, "TRANSFER_IN", "2025-06-05", "100", "0")
    # A statement that still lists the old share a few days later adds nothing either.
    world.event(other, world.old, "OPENING_LOT", "2025-06-06", "100", "0", detail=opening)
    _merge(world)
    led, rep, held = _holdings(world)
    assert _units(world, held, rep) == (D(0), D(50), D(10000))
    assert not compute_unmatched_sales(led, rep)


# --- G2 and G3: shares bought through a broker ------------------------------------------------


def test_g2_broker_shares_moved_between_two_demats_after_the_merger(world: World) -> None:
    _demat(world, DEMAT_1), _demat(world, DEMAT_2)
    _tradebook(world, "100")
    out = [("03-06-2025", OLD, "DR", "100.000", "")]
    into = [("05-06-2025", OLD, "CR", "100.000", "")]
    for ext, rows in ((DEMAT_1, out), (DEMAT_2, into)):
        raw = _cdsl(ext, rows, []).replace(b"1208160000000000", b"")
        _import(world, raw, f"{ext}.csv")
    _merge(world)
    led, rep, held = _holdings(world)
    assert _units(world, held, rep) == (D(0), D(50), D(10000))
    assert not compute_unmatched_sales(led, rep)


@pytest.mark.parametrize("words", ["Corporate Action Split", ""])
@pytest.mark.parametrize("action", ["merger", "split"])
@pytest.mark.parametrize("at_broker", ["100", "70"])
def test_g3_the_actions_own_rows_in_two_demats_with_a_broker(
    world: World, action: str, at_broker: str, words: str
) -> None:
    """70 shares sit in one demat and 30 in the other, bought through a broker in whole or part."""
    _demat(world, DEMAT_1)
    second = _demat(world, DEMAT_2)
    if at_broker == "100":
        _tradebook(world, "100")
    else:
        rows = ("OLD", OLD, "2020-01-10", "buy", "70", "100", "T1")
        _import(world, zerodha(rows), "tradebook.csv")
        world.buy(second, world.old, "2020-01-10", "30", "3000")
    for ext, units in ((DEMAT_1, D(70)), (DEMAT_2, D(30))):
        got = units / 2 if action == "merger" else units * 2
        rows = [
            ("15-06-2025", OLD, "DR", f"{units}.000", words),
            ("15-06-2025", NEW, "CR", f"{got}", words),
        ]
        _import(world, _cdsl(ext, rows, [(NEW, "NEW Ltd", f"{got}")]), f"{ext}.csv")
    (_merge if action == "merger" else _split)(world)
    led, rep, held = _holdings(world)
    expected = D(50) if action == "merger" else D(200)
    assert (held[world.new].units, held[world.new].cost_basis) == (expected, D(10000))
    assert not compute_unmatched_sales(led, rep)
    assert {row.status for row in compute_reconcile(led)} <= {"match"}


# --- G4: two demats with equal holdings -------------------------------------------------------


@pytest.mark.parametrize("words", ["Corporate Action Split", ""])
def test_g4_equal_holdings_keep_their_cost_in_a_split_with_a_new_isin(
    world: World, words: str
) -> None:
    files = []
    for ext in (DEMAT_1, DEMAT_2):
        world.buy(_demat(world, ext), world.old, "2020-01-10", "50", "5000")
        rows = [
            ("15-06-2025", OLD, "DR", "50.000", words),
            ("15-06-2025", NEW, "CR", "100.000", words),
        ]
        raw = _cdsl(ext, rows, [(NEW, "NEW Ltd", "100.000")]).replace(b"1208160000000000", b"")
        files.append((raw, f"{ext}.csv"))
    for raw, name in files:
        _import(world, raw, name)
    _split(world)
    led, rep, held = _holdings(world)
    assert (held[world.new].units, held[world.new].cost_basis) == (D(200), D(10000))
    assert not compute_unmatched_sales(led, rep)


# --- G5: what is known about a lot changes on the effective date, also in transit -------------


@pytest.mark.parametrize("in_transit", [False, True])
def test_g5_the_2018_value_of_shares_in_transit_over_a_merger(
    world: World, in_transit: bool
) -> None:
    with write_tx(world.conn):
        for inst, value in ((world.old, "200"), (world.new, "90")):
            world.conn.execute(
                "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, ?, 'user')",
                (inst, value),
            )
    seller = world.acc_a
    world.buy(world.acc_a, world.old, "2017-01-10", "100", "10000")
    if in_transit:
        seller = world.account(PAN_A, "A2")
        world.event(world.acc_a, world.old, "TRANSFER_OUT", "2025-06-02", "100", "0")
        world.event(seller, world.old, "TRANSFER_IN", "2025-06-04", "100", "0")
    world.sell(seller, world.new, "2025-09-01", "50", "30000")
    _merge(world)
    led, rep, _held = _holdings(world)
    (gain,) = realized_gains(led, "2025-26", PAN_A, rep).rows
    # 100 old shares at 200 are worth 20,000: 30,000 - 20,000.
    assert (gain.gain, gain.term) == (D(10000), "LTCG")


@pytest.mark.parametrize("in_transit", [False, True])
def test_g5_the_holding_period_after_a_split_of_shares_in_transit(
    world: World, in_transit: bool
) -> None:
    seller = world.acc_a
    world.buy(world.acc_a, world.old, "2017-01-10", "100", "10000")
    if in_transit:
        seller = world.account(PAN_A, "A2")
        world.event(world.acc_a, world.old, "TRANSFER_OUT", "2025-06-02", "100", "0")
        world.event(seller, world.old, "TRANSFER_IN", "2025-06-04", "100", "0")
    world.sell(seller, world.new, "2025-09-01", "200", "30000")
    _split(world)
    led, rep, _held = _holdings(world)
    (match,) = [m for m in rep.closed_matches if m.sell_event_type == "SELL"]
    assert (match.units, match.cost_amount) == (D(200), D(10000))
    assert match.split_date == date(2025, 6, 3)


# --- G6: what a statement leaves open stays open through the merger ---------------------------


def _parts(rep, sale: int) -> tuple[Decimal, Decimal]:
    """(known, unknown) units of one sale."""
    rows = [m for m in rep.closed_matches if m.sell_event_id == sale]
    known = sum((m.units for m in rows if m.cost_known and m.acquired_known), D(0))
    return known, sum((m.units for m in rows), D(0)) - known


def _opening(w: World, acc: int, inst: int, on: str, qty: str) -> int:
    detail = {"opening_balance_only": True, "demat_opening_balance": True}
    return w.event(acc, inst, "OPENING_LOT", on, qty, "0", detail=detail)


@pytest.mark.parametrize(
    ("ratio", "statement", "unknown"),
    [(("1", "1"), "70", "10"), (("1", "2"), "35", "10"), (("2", "1"), "140", "10")],
)
def test_g6_a_statement_after_the_merger_reaches_sales_before_it(
    world: World, ratio: tuple[str, str], statement: str, unknown: str
) -> None:
    """100 bought, 40 sold, and the statement shows 10 old shares more than the 60 left."""
    acc = _demat(world, DEMAT_1)
    world.buy(acc, world.old, "2020-01-10", "100", "10000")
    sale = world.sell(acc, world.old, "2025-04-15", "40", "8000")
    _merge(world, *ratio)
    _opening(world, acc, world.new, "2025-07-31", statement)
    _led, rep, held = _holdings(world)
    assert held[world.new].units == D(statement)
    assert _parts(rep, sale) == (D(40) - D(unknown), D(unknown))


def test_g6_an_entered_date_before_the_sale_reaches_through_the_merger(world: World) -> None:
    acc = _demat(world, DEMAT_1)
    world.buy(acc, world.old, "2020-01-10", "100", "10000")
    sale = world.sell(acc, world.old, "2025-04-15", "40", "8000")
    _merge(world, "1", "1")
    detail = {
        "opening_balance_only": True,
        "demat_opening_balance": True,
        "cost_known": True,
        "acquired_known": True,
        "original_acq_date": "2018-05-10",
    }
    world.event(acc, world.new, "OPENING_LOT", "2025-07-31", "70", "1000", detail=detail)
    _led, rep, held = _holdings(world)
    assert held[world.new].units == D(70)
    assert _parts(rep, sale) == (D(30), D(10))
    # The 10 units with the entered date were sold first, so the ones still here are younger.
    (late,) = [lot for lot in rep.open_lots if lot.remaining_units == 10]
    assert not late.acquired_known


@pytest.mark.parametrize("merged", [False, True])
def test_g6_units_moved_before_a_statement_stay_in_doubt_after_the_merger(
    world: World, merged: bool
) -> None:
    first, second = _demat(world, DEMAT_1), _demat(world, DEMAT_2)
    world.buy(first, world.old, "2020-01-10", "100", "10000")
    world.buy(second, world.old, "2021-01-10", "30", "9000")
    world.event(first, world.old, "TRANSFER_OUT", "2025-03-03", "60", "0")
    world.event(second, world.old, "TRANSFER_IN", "2025-03-03", "60", "0")
    _opening(world, first, world.old, "2025-04-30", "60")
    if merged:
        _merge(world, "1", "1")
    sale = world.sell(second, world.new if merged else world.old, "2025-09-01", "90", "90000")
    _led, rep, _held = _holdings(world)
    assert _parts(rep, sale) == (D(50), D(40))


@pytest.mark.parametrize("statement_first", [False, True])
def test_g6_a_statement_of_the_parent_reaches_the_demerged_shares(
    world: World, statement_first: bool
) -> None:
    """What the parent's statement adds may have been there at the demerger."""
    acc = _demat(world, DEMAT_1)
    world.buy(acc, world.old, "2020-01-10", "100", "10000")
    create_action(
        world.conn,
        parse_draft(
            instrument_id=world.old,
            action_kind="DEMERGER",
            ex_date=DAY,
            ratio_num="1",
            ratio_den="1",
            new_instrument_id=world.new,
            new_cost_pct="20",
        ),
    )
    statement_day, sale_day = ("2025-07-01", "2025-08-01")
    if not statement_first:
        statement_day, sale_day = sale_day, statement_day
    sale = world.sell(acc, world.new, sale_day, "40", "8000")
    _opening(world, acc, world.old, statement_day, "110")
    _led, rep, _held = _holdings(world)
    assert _parts(rep, sale) == (D(30), D(10))


def test_g6_every_order_of_entering_gives_the_same(tmp_path: Path) -> None:
    seen = set()
    for n, order in enumerate(itertools.permutations(range(3))):
        w = bump_far_ids(World(tmp_path / str(n)))
        w.old, w.new = w.instrument(name="OLD Ltd", isin=OLD), w.instrument(name="NEW Ltd", isin=NEW)
        acc = _demat(w, DEMAT_1)
        steps = [
            lambda w=w, acc=acc: w.buy(acc, w.old, "2020-01-10", "101", "10000"),
            lambda w=w, acc=acc: w.sell(acc, w.old, "2025-04-15", "40", "8000"),
            lambda w=w, acc=acc: _opening(w, acc, w.new, "2025-07-31", "36"),
        ]
        ids = {i: steps[i]() for i in order}
        _merge(w)
        _led, rep, held = _holdings(w)
        seen.add((_parts(rep, ids[1]), held[w.new].units))
        w.conn.close()
    assert len(seen) == 1
