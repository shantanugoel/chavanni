"""Bonus and split replay: whole bonus shares, allotment dates and the dropped fraction (issue #25).

Every expected figure below is worked by hand from the rule in
docs/tax-rules.md#corporate-actions-and-transfers. PANs, names and account numbers are made up.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ca_world import PAN_A, World
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.tax.gains import realized_gains

D = Decimal


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.conn.close()


def _units(lots) -> Decimal:
    return sum((lot.remaining_units for lot in lots), D(0))


def test_one_for_one_bonus_on_100_shares_gives_200(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1")
    lots = world.lots(inst)
    assert _units(lots) == D(200)
    bonus = [lot for lot in lots if lot.event_type == "BONUS"]
    assert len(bonus) == 1 and bonus[0].remaining_units == D(100)
    assert bonus[0].remaining_cost == D(0) and bonus[0].acq_date == date(2021, 3, 1)
    # The bought lot keeps all the cost.
    assert sum((lot.remaining_cost for lot in lots), D(0)) == D(50000)


def test_one_for_two_on_15_shares_gives_7_new_shares_and_a_recorded_half(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "15", "15000")
    ca = world.action(inst, "BONUS", "2021-03-01", "1", "2")
    rep = world.replay()
    lots = [lot for lot in rep.open_lots if lot.instrument_id == inst]
    assert _units(lots) == D(22)
    (effect,) = rep.corporate_action_effects
    assert effect.action_id == ca and effect.account_id == world.acc_a
    assert effect.units_held == D(15)
    assert effect.exact_units == D("7.5")
    assert effect.credited_units == D(7)
    assert effect.dropped_units == D("0.5")


def test_rounding_is_on_each_accounts_total_not_each_lot(world: World) -> None:
    inst = world.instrument()
    # Three lots of 5 in one account: 15 shares. Per lot, 1-for-2 would drop 3 halves (2 + 2 + 2 = 6);
    # on the account's total of 15 it gives 7.
    for day in ("2020-01-10", "2020-02-10", "2020-03-10"):
        world.buy(world.acc_a, inst, day, "5", "5000")
    world.action(inst, "BONUS", "2021-03-01", "1", "2")
    bonus = [lot for lot in world.lots(inst) if lot.event_type == "BONUS"]
    assert [lot.remaining_units for lot in bonus] == [D(7)]
    assert _units(world.lots(inst)) == D(22)


def test_two_accounts_with_odd_holdings_round_separately(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "15", "15000")
    world.buy(world.acc_b, inst, "2020-01-10", "9", "9000")
    world.action(inst, "BONUS", "2021-03-01", "1", "2")
    rep = world.replay()
    by_acc = {e.account_id: e for e in rep.corporate_action_effects}
    # 15 x 1/2 = 7.5 -> 7 and 9 x 1/2 = 4.5 -> 4. The two accounts together would have given 12.
    assert by_acc[world.acc_a].credited_units == D(7) and by_acc[world.acc_a].dropped_units == D("0.5")
    assert by_acc[world.acc_b].credited_units == D(4) and by_acc[world.acc_b].dropped_units == D("0.5")
    assert _units(world.lots(inst, world.acc_a)) == D(22)
    assert _units(world.lots(inst, world.acc_b)) == D(13)


def test_exact_thirds_do_not_lose_a_share_to_decimal_division(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "3", "3000")
    world.action(inst, "BONUS", "2021-03-01", "1", "3")  # 3 x 1/3 is exactly 1
    (effect,) = world.replay().corporate_action_effects
    assert effect.credited_units == D(1) and effect.dropped_units == D(0)


def test_a_holding_that_earns_less_than_one_share_gets_none_and_records_it(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "1", "1000")
    world.action(inst, "BONUS", "2021-03-01", "1", "2")
    rep = world.replay()
    assert _units([lot for lot in rep.open_lots if lot.instrument_id == inst]) == D(1)
    (effect,) = rep.corporate_action_effects
    assert effect.credited_units == D(0) and effect.dropped_units == D("0.5")


def test_mutual_fund_units_keep_their_fraction(world: World) -> None:
    inst = world.instrument("mutual_fund", "Beta Fund", "INF000B01012")
    world.buy(world.acc_a, inst, "2020-01-10", "15", "15000")
    world.action(inst, "BONUS", "2021-03-01", "1", "2")
    rep = world.replay()
    assert _units([lot for lot in rep.open_lots if lot.instrument_id == inst]) == D("22.5")
    (effect,) = rep.corporate_action_effects
    assert effect.credited_units == D("7.5") and effect.dropped_units == D(0)


def test_etf_rounds_down_like_a_share(world: World) -> None:
    inst = world.instrument("etf", "Gamma BeES", "INF000C01013")
    world.buy(world.acc_a, inst, "2020-01-10", "15", "15000")
    world.action(inst, "BONUS", "2021-03-01", "1", "2")
    assert _units([lot for lot in world.lots(inst) if lot.event_type == "BONUS"]) == D(7)


def test_two_bonuses_in_a_row_the_second_counts_the_first(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2019-01-10", "15", "15000")
    world.action(inst, "BONUS", "2020-03-01", "1", "2")  # 15 + 7 = 22
    world.action(inst, "BONUS", "2021-03-01", "1", "2")  # 22 x 1/2 = 11 -> 33
    assert _units(world.lots(inst)) == D(33)
    assert sorted(lot.remaining_units for lot in world.lots(inst) if lot.event_type == "BONUS") == [
        D(7),
        D(11),
    ]


def test_bonus_after_a_partial_sale_counts_only_the_units_still_held(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.sell(world.acc_a, inst, "2020-06-10", "40", "24000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1")
    lots = world.lots(inst)
    assert _units(lots) == D(120)
    assert [lot.remaining_units for lot in lots if lot.event_type == "BONUS"] == [D(60)]
    # 60 x 500 of cost is left on the bought lot.
    assert [lot.remaining_cost for lot in lots if lot.event_type == "BUY"] == [D(30000)]


def test_units_bought_on_the_ex_date_get_no_bonus(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "10", "5000")
    world.buy(world.acc_a, inst, "2021-03-01", "10", "9000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1")
    assert [lot.remaining_units for lot in world.lots(inst) if lot.event_type == "BONUS"] == [D(10)]


def test_bonus_lot_starts_on_the_allotment_date_when_known(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1", allotment="2021-03-05")
    (bonus,) = [lot for lot in world.lots(inst) if lot.event_type == "BONUS"]
    assert bonus.acq_date == date(2021, 3, 5)
    (effect,) = world.replay().corporate_action_effects
    assert effect.credited_on == date(2021, 3, 5) and effect.credited_on_is_allotment_date is True


def test_bonus_lot_starts_on_the_ex_date_without_an_allotment_date(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1")
    (bonus,) = [lot for lot in world.lots(inst) if lot.event_type == "BONUS"]
    assert bonus.acq_date == date(2021, 3, 1)
    (effect,) = world.replay().corporate_action_effects
    assert effect.credited_on == date(2021, 3, 1) and effect.credited_on_is_allotment_date is False


def test_a_sale_between_ex_date_and_allotment_date_cannot_use_the_bonus_shares(world: World) -> None:
    """The bonus shares are credited on the allotment date (FIFO is by date credited), so a sale
    before it uses only the older lot, and units beyond it are an unmatched sale."""
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1", allotment="2021-03-08")
    world.sell(world.acc_a, inst, "2021-03-04", "100", "90000")
    rep = world.replay()
    lots = [lot for lot in rep.open_lots if lot.instrument_id == inst]
    # The 100 sold came from the bought lot; the 100 bonus shares arrive later and are untouched.
    assert [(lot.event_type, lot.remaining_units, lot.acq_date) for lot in lots] == [
        ("BONUS", D(100), date(2021, 3, 8))
    ]
    (match,) = [m for m in rep.closed_matches if m.instrument_id == inst]
    assert match.lot_event_type == "BUY" and match.cost_amount == D(50000)
    assert rep.unmatched_disposals == []


def test_selling_more_than_the_old_lot_before_allotment_is_an_unmatched_sale(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1", allotment="2021-03-08")
    world.sell(world.acc_a, inst, "2021-03-04", "150", "135000")
    rep = world.replay()
    (short,) = [u for u in rep.unmatched_disposals if u.instrument_id == inst]
    assert short.units == D(50)
    # The bonus lot is still credited whole afterwards.
    assert [lot.remaining_units for lot in rep.open_lots if lot.event_type == "BONUS"] == [D(100)]


def test_a_sale_after_the_allotment_date_takes_the_oldest_lot_first(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    world.action(inst, "BONUS", "2021-03-01", "1", "1", allotment="2021-03-08")
    world.sell(world.acc_a, inst, "2021-03-09", "150", "135000")
    rep = world.replay()
    assert [(m.lot_event_type, m.units) for m in rep.closed_matches if m.instrument_id == inst] == [
        ("BUY", D(100)),
        ("BONUS", D(50)),
    ]


def test_allotment_date_sets_the_holding_period_of_the_bonus_shares(world: World) -> None:
    """Sold 12 months and 2 days after the ex-date, but only 11 months 28 days after allotment."""
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2022-01-10", "10", "5000")
    world.action(inst, "BONUS", "2024-01-30", "1", "1", allotment="2024-02-05")
    # Sold from the bonus lot only: 10 old shares sold first, then 5 of the bonus shares.
    world.sell(world.acc_a, inst, "2025-02-02", "15", "15000")
    rep = realized_gains(load_ledger(world.conn, as_of=date(2026, 12, 10)), "2024-25", PAN_A)
    bonus_rows = [r for r in rep.rows if r.lot_id < 0]
    assert len(bonus_rows) == 1
    assert bonus_rows[0].acq_date == date(2024, 2, 5)
    assert bonus_rows[0].term == "STCG"


def test_without_allotment_date_the_ex_date_is_the_holding_period_start(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2022-01-10", "10", "5000")
    world.action(inst, "BONUS", "2024-01-30", "1", "1")
    world.sell(world.acc_a, inst, "2025-02-02", "15", "15000")
    rep = realized_gains(load_ledger(world.conn, as_of=date(2026, 12, 10)), "2024-25", PAN_A)
    bonus_rows = [r for r in rep.rows if r.lot_id < 0]
    assert bonus_rows[0].acq_date == date(2024, 1, 30)
    assert bonus_rows[0].term == "LTCG"


def test_a_split_still_keeps_fractions_and_original_dates(world: World) -> None:
    """docs/tax-rules.md is silent on fractions of split shares: splits stay as they were."""
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "15", "15000")
    world.action(inst, "SPLIT", "2021-03-01", "5", "2")  # each 2 old became 5 new: 15 -> 37.5
    (lot,) = world.lots(inst)
    assert lot.remaining_units == D("37.5") and lot.acq_date == date(2020, 1, 10)


def test_retired_actions_are_not_replayed(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-01-10", "100", "50000")
    ca = world.action(inst, "BONUS", "2021-03-01", "1", "1")
    with write_tx(world.conn):
        world.conn.execute(
            "UPDATE corporate_actions SET retired_at = '2026-12-01T00:00:00+00:00', "
            "retired_reason = 'deleted' WHERE id = ?",
            (ca,),
        )
    assert _units(world.lots(inst)) == D(100)
    assert world.replay().corporate_action_effects == []


# --- A split between a bonus's ex-date and its allotment date (issue #25) -------------------------
#
# 100 shares bought 2020-06-01. 1:1 bonus, ex-date 2021-01-01, allotted 2021-01-10. A 1:5 split
# ("each 1 old share became 5 new") on the date given. Worked by hand, in replay order (on one day
# a split runs before an entitlement and before a credit):
#   split 2020-12-31 (before the ex-date): 100 -> 500; the bonus is entitled on 500: +500 = 1,000.
#   split 2021-01-01 (the ex-date): the split runs first, 500 held at the entitlement: +500 = 1,000.
#   split 2021-01-05 (between): entitled on 100 at the ex-date, the 100 waiting become 500 before
#       they arrive: 500 + 500 = 1,000 (not 600).
#   split 2021-01-10 (the allotment date): the split runs before the credit, so the 100 waiting are
#       500 when credited: 1,000 (not 600).
#   split 2021-01-11 (after): the bonus lot of 100 is split like any lot: 500 + 500 = 1,000.


@pytest.mark.parametrize(
    "split_on", ["2020-12-31", "2021-01-01", "2021-01-05", "2021-01-10", "2021-01-11"]
)
def test_a_split_around_a_bonus_gives_1000_wherever_it_falls(world: World, split_on: str) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "100", "50000")
    world.action(inst, "BONUS", "2021-01-01", "1", "1", allotment="2021-01-10")
    world.action(inst, "SPLIT", split_on, "5", "1")
    lots = world.lots(inst)
    assert _units(lots) == D(1000)
    bought = [lot for lot in lots if lot.event_type == "BUY"]
    bonus = [lot for lot in lots if lot.event_type == "BONUS"]
    assert [lot.remaining_units for lot in bought] == [D(500)]
    assert [(lot.remaining_units, lot.acq_date) for lot in bonus] == [(D(500), date(2021, 1, 10))]
    assert sum((lot.remaining_cost for lot in lots), D(0)) == D(50000)
    (effect,) = world.replay().corporate_action_effects
    # What the bonus gave when it arrived: a split after the allotment date splits the lot instead.
    held, credited = {
        "2020-12-31": (500, 500),
        "2021-01-01": (500, 500),
        "2021-01-05": (100, 500),
        "2021-01-10": (100, 500),
        "2021-01-11": (100, 100),
    }[split_on]
    assert (effect.units_held, effect.credited_units) == (D(held), D(credited))
    assert effect.dropped_units == D(0) and effect.credited_on == date(2021, 1, 10)


def test_a_split_between_scales_the_dropped_fraction_and_rounds_again(world: World) -> None:
    """15 held, 1 new for every 2: 7 + a half. A 1:5 split before the allotment makes that
    7.5 x 5 = 37.5: 37 whole shares and a half dropped (the fraction scaled, rounded once)."""
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "15", "15000")
    world.action(inst, "BONUS", "2021-01-01", "1", "2", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-05", "5", "1")
    (effect,) = world.replay().corporate_action_effects
    assert (effect.credited_units, effect.dropped_units, effect.exact_units) == (D(37), D("0.5"), D("37.5"))
    assert _units(world.lots(inst)) == D(75) + D(37)


def test_a_consolidation_between_rounds_down_again(world: World) -> None:
    """15 held, 1 for 2: 7.5. Each 2 old became 1 new: 7.5 / 2 = 3.75, so 3 whole and 0.75 dropped."""
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "15", "15000")
    world.action(inst, "BONUS", "2021-01-01", "1", "2", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-05", "1", "2")
    (effect,) = world.replay().corporate_action_effects
    assert (effect.credited_units, effect.dropped_units) == (D(3), D("0.75"))


def test_rounding_again_uses_exact_numbers_not_a_rounded_third(world: World) -> None:
    """10 held, 1 for 3 is 3 and a third. A 3:1 split makes that exactly 10 whole shares with
    nothing dropped; going through a rounded 3.3333... would give 9 and a bit."""
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "10", "10000")
    world.action(inst, "BONUS", "2021-01-01", "1", "3", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-05", "3", "1")
    (effect,) = world.replay().corporate_action_effects
    assert (effect.credited_units, effect.dropped_units) == (D(10), D(0))


def test_a_fund_keeps_the_scaled_fraction(world: World) -> None:
    inst = world.instrument(kind="mutual_fund", name="Beta Fund", isin="INF000B01011")
    world.buy(world.acc_a, inst, "2020-06-01", "15", "15000")
    world.action(inst, "BONUS", "2021-01-01", "1", "2", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-05", "5", "1")
    (effect,) = world.replay().corporate_action_effects
    assert (effect.credited_units, effect.dropped_units) == (D("37.5"), D(0))


def test_each_account_scales_its_own_waiting_bonus(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "15", "15000")
    world.buy(world.acc_b, inst, "2020-06-01", "9", "9000")
    world.action(inst, "BONUS", "2021-01-01", "1", "2", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-05", "5", "1")
    got = {e.account_id: (e.credited_units, e.dropped_units) for e in world.replay().corporate_action_effects}
    # 15: 7.5 x 5 = 37.5; 9: 4.5 x 5 = 22.5
    assert got == {world.acc_a: (D(37), D("0.5")), world.acc_b: (D(22), D("0.5"))}


def test_two_splits_between_multiply(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "100", "50000")
    world.action(inst, "BONUS", "2021-01-01", "1", "1", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-03", "5", "1")
    world.action(inst, "SPLIT", "2021-01-06", "2", "1")
    assert _units(world.lots(inst)) == D(2000)  # 100 x 10 old + 100 x 10 bonus


def test_shares_not_yet_credited_are_reported_as_pending(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2020-06-01", "100", "50000")
    world.action(inst, "BONUS", "2021-01-01", "1", "1", allotment="2021-01-10")
    world.action(inst, "SPLIT", "2021-01-05", "5", "1")
    # Seen on 7 Jan: the 500 old shares are held, the 500 bonus shares are due on 10 Jan.
    seen = world.replay(as_of=date(2021, 1, 7))
    assert _units(lot for lot in seen.open_lots if lot.instrument_id == inst) == D(500)
    (pending,) = seen.pending_bonus_credits
    assert (pending.credited_units, pending.credited_on) == (D(500), date(2021, 1, 10))
    # Seen on the ex-date itself, nothing split yet: 100 due.
    (on_ex,) = world.replay(as_of=date(2021, 1, 1)).pending_bonus_credits
    assert on_ex.credited_units == D(100)
    # On the allotment date and after, nothing is waiting.
    assert world.replay(as_of=date(2021, 1, 10)).pending_bonus_credits == []
    assert world.replay().pending_bonus_credits == []
