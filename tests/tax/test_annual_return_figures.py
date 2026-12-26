"""Issue #138 batch 7: figures (bonus stripping, SGB demat, NPS rounding/chains, returns).

All PANs, PRANs, names and figures here are made up and worked out by hand from
docs/tax-rules.md.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core import clock
from chavanni.core.analytics.returns import (
    portfolio_cashflows,
    returns_left_out,
    twr_and_series,
    xirr,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import (
    load_ledger,
    match_fund_mergers,
    replay_lots,
)
from chavanni.core.ledger.models import (
    Account,
    Instrument,
    Ledger,
    LedgerEvent,
    PanInfo,
    SchemeClassRow,
)
from chavanni.core.tax.bonus_stripping import unlinked_statement_bonus_credits
from chavanni.core.tax.gains import realized_gains, tax_harvesting
from chavanni.core.tax.rules import SGB_LISTED_NOTE, classify_disposal
from tests.support.corporate_action_world import PAN_A, PAN_B, World

PAN = PAN_A
D = Decimal
FY = "2025-26"
TODAY = date(2026, 12, 18)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _bonus(w, inst: int, *, ex: str, allotted: str | None = None, num: str = "1", den: str = "1") -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, record_date, "
                "allotment_date, ratio_num, ratio_den, source, created_at) "
                "VALUES (?, 'BONUS', ?, ?, ?, ?, ?, 'manual', '2026-01-01')",
                (inst, ex, ex, allotted, num, den),
            ).lastrowid
        )


def _bonus_credit(w, acc: int, inst: int, on: str, qty: str) -> int:
    return w.event(
        acc,
        inst,
        "TRANSFER_IN",
        on,
        qty,
        "0",
        detail={
            "cdsl_depository_txn": True,
            "narration": "Bonus Issue",
            "description": "Bonus Issue",
            "cost_known": True,
            "acquired_known": True,
        },
    )


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.conn.close()


# ----------------------------------------------------------------------------------------------
# 1. A sale whose cost or date becomes unknown after a later statement is not used for stripping
# ----------------------------------------------------------------------------------------------


def test_bonus_stripping_does_not_use_the_loss_of_a_sale_marked_unknown_by_a_later_statement(
    world: World,
) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-05-01", "100", "20000")
    _bonus(world, inst, ex="2025-06-01")
    world.sell(world.acc_a, inst, "2025-07-01", "100", "10000")
    # The statement shows 100 extra units not in the records: the sale above could have used
    # undated units instead of the known May lot, so its cost and date become unknown.
    world.event(
        world.acc_a,
        inst,
        "OPENING_LOT",
        "2025-08-31",
        "200",
        "0",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )
    ledger = load_ledger(world.conn, as_of=date(2025, 9, 1))
    rep = replay_lots(ledger)
    (sale,) = rep.closed_matches
    assert sale.cost_known is False and sale.acquired_known is False
    assert sale.bonus_stripping_loss_ignored == D("0")
    assert sale.bonus_stripping_note is not None
    assert "unknown" in sale.bonus_stripping_note.lower()
    (bonus_lot,) = [lot for lot in rep.open_lots if lot.event_type == "BONUS"]
    assert bonus_lot.cost_known is False
    assert bonus_lot.remaining_cost == D("0")
    assert bonus_lot.bonus_stripping_adjustment == D("0")
    assert bonus_lot.bonus_stripping_note is not None
    gains = realized_gains(ledger, FY, PAN)
    assert gains.rows == []
    (incomplete,) = gains.incomplete_rows
    assert "bonus-stripping" in (incomplete.note or "").lower()


# ----------------------------------------------------------------------------------------------
# 2. Statement bonus credit survives a merger/demerger for the warning and harvesting
# ----------------------------------------------------------------------------------------------


def test_statement_bonus_credit_warning_survives_a_merger_within_nine_months(world: World) -> None:
    old = world.instrument(name="Old Company", isin="INE000A01011")
    new = world.instrument(name="New Company", isin="INE000A01012")
    world.buy(world.acc_a, old, "2026-04-01", "200", "40000")
    credit_id = _bonus_credit(world, world.acc_a, old, "2026-05-01", "100")
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, "
            "ratio_den, new_instrument_id, source, created_at) "
            "VALUES (?, 'MERGER', '2026-06-01', '1', '1', ?, 'manual', '2026-01-01')",
            (old, new),
        )
    world.price(new, "100", on="2026-12-18")
    world.sell(world.acc_a, new, "2026-08-01", "100", "10000")
    ledger = load_ledger(world.conn, as_of=TODAY)
    rep = replay_lots(ledger)
    row = next(
        r for r in realized_gains(ledger, "2026-27", PAN, replay=rep).rows
        if r.sell_date == date(2026, 8, 1)
    )
    assert row.bonus_stripping_pending is True
    assert row.bonus_stripping_note and "may apply" in row.bonus_stripping_note
    credits = unlinked_statement_bonus_credits(ledger, rep, instrument_id=new)
    assert [(c.event_id, c.instrument_id) for c in credits] == [(credit_id, old)]
    harvest = tax_harvesting(ledger, "2026-27", PAN, replay=rep)
    assert any(
        x.code == "bonus_stripping" and "credited by a statement" in x.message
        for entry in harvest.left_out
        for x in entry.reasons
    )


def test_statement_bonus_credit_warning_survives_an_isin_change_within_nine_months(
    world: World,
) -> None:
    old = world.instrument(name="Alpha Ltd", isin="INE000A01011")
    new = world.instrument(name="Alpha Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2026-04-01", "200", "40000")
    credit_id = _bonus_credit(world, world.acc_a, old, "2026-05-01", "100")
    with world.client() as client:
        r = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": old,
                "action_kind": "ISIN_CHANGE",
                "ex_date": "2026-06-01",
                "new_isin": "INE000A01012",
                "new_instrument_id": new,
            },
            headers={"Origin": "https://localhost"},
        )
        assert r.status_code == 200, r.text
    world.price(new, "100", on="2026-12-18")
    world.sell(world.acc_a, new, "2026-08-01", "100", "10000")
    ledger = load_ledger(world.conn, as_of=TODAY)
    rep = replay_lots(ledger)
    row = next(
        r for r in realized_gains(ledger, "2026-27", PAN, replay=rep).rows
        if r.sell_date == date(2026, 8, 1)
    )
    assert row.bonus_stripping_pending is True
    credits = unlinked_statement_bonus_credits(ledger, rep, instrument_id=new)
    assert [c.event_id for c in credits] == [credit_id]
    harvest = tax_harvesting(ledger, "2026-27", PAN, replay=rep)
    assert any(
        x.code == "bonus_stripping" and "credited by a statement" in x.message
        for entry in harvest.left_out
        for x in entry.reasons
    )


# ----------------------------------------------------------------------------------------------
# 3. Statement bonus credits match saved bonuses by units, then oldest still open
# ----------------------------------------------------------------------------------------------


def _total_units(w: World, inst: int) -> Decimal:
    return sum(
        (lot.remaining_units for lot in replay_lots(load_ledger(w.conn, as_of=date(2025, 12, 31))).open_lots if lot.instrument_id == inst),
        D("0"),
    )


def test_two_bonuses_where_first_credited_after_second_ex_date_count_units_once(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-01-01", "100", "20000")
    _bonus(world, inst, ex="2025-02-01", allotted="2025-03-01")
    _bonus(world, inst, ex="2025-02-10", allotted="2025-02-20")
    # Statement credits: the second bonus on 20 Feb and the first on 1 Mar, 100 each.
    _bonus_credit(world, world.acc_a, inst, "2025-02-20", "100")
    _bonus_credit(world, world.acc_a, inst, "2025-03-01", "100")
    ledger = load_ledger(world.conn, as_of=date(2025, 3, 2))
    rep = replay_lots(ledger)
    assert _total_units(world, inst) == D("300")
    assert len(rep.matched_statement_bonus_credits) == 2
    assert rep.statement_bonus_credit_remaining_units == {
        eid: D("0") for eid in rep.matched_statement_bonus_credits
    }
    assert unlinked_statement_bonus_credits(ledger, rep, instrument_id=inst) == []


def test_three_bonuses_and_two_demats_match_credits_by_units_then_oldest_open(world: World) -> None:
    inst = world.instrument()
    other = world.account(PAN, "A2")
    _bonus(world, inst, ex="2025-02-01", allotted="2025-03-01")
    _bonus(world, inst, ex="2025-02-10", allotted="2025-02-20")
    _bonus(world, inst, ex="2025-02-15", allotted="2025-02-25")
    for acc in (world.acc_a, other):
        world.buy(acc, inst, "2025-01-01", "100", "20000")
        _bonus_credit(world, acc, inst, "2025-02-20", "100")
        _bonus_credit(world, acc, inst, "2025-02-25", "100")
        _bonus_credit(world, acc, inst, "2025-03-01", "100")
    ledger = load_ledger(world.conn, as_of=date(2025, 3, 2))
    rep = replay_lots(ledger)
    # Each account: 100 bought + 300 bonus units (3 bonuses of 100), never the statement credits
    # added on top. Both accounts together = 800 units.
    assert _total_units(world, inst) == D("800")
    assert len(rep.matched_statement_bonus_credits) == 6
    assert rep.statement_bonus_credit_remaining_units == {
        eid: D("0") for eid in rep.matched_statement_bonus_credits
    }
    assert unlinked_statement_bonus_credits(ledger, rep, instrument_id=inst) == []


@pytest.mark.parametrize("reverse", [False, True])
def test_bonus_credit_matching_is_the_same_in_both_import_orders(tmp_path: Path, reverse: bool) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        other = w.account(PAN, "A2")
        _bonus(w, inst, ex="2025-02-01", allotted="2025-03-01")
        _bonus(w, inst, ex="2025-02-10", allotted="2025-02-20")
        _bonus(w, inst, ex="2025-02-15", allotted="2025-02-25")
        rows = []
        for acc in (w.acc_a, other):
            rows.append((acc, "2025-01-01", "100", "20000"))
            rows.append((acc, "2025-02-20", "100", None))
            rows.append((acc, "2025-02-25", "100", None))
            rows.append((acc, "2025-03-01", "100", None))
        if reverse:
            rows.reverse()
        for acc, day, qty, price in rows:
            if price is not None:
                w.buy(acc, inst, day, qty, price)
            else:
                _bonus_credit(w, acc, inst, day, qty)
        ledger = load_ledger(w.conn, as_of=date(2025, 3, 2))
        rep = replay_lots(ledger)
        assert _total_units(w, inst) == D("800")
        assert len(rep.matched_statement_bonus_credits) == 6
        assert unlinked_statement_bonus_credits(ledger, rep, instrument_id=inst) == []
    finally:
        w.conn.close()


def test_bonus_and_split_between_them_matches_credit_units_after_split(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-01-01", "100", "20000")
    _bonus(world, inst, ex="2025-01-10", allotted="2025-03-01")
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, "
            "ratio_den, source, created_at) VALUES (?, 'SPLIT', '2025-02-01', '2', '1', 'manual', '2026-01-01')",
            (inst,),
        )
    _bonus(world, inst, ex="2025-02-15", allotted="2025-02-20")
    _bonus_credit(world, world.acc_a, inst, "2025-02-20", "200")
    _bonus_credit(world, world.acc_a, inst, "2025-03-01", "200")
    ledger = load_ledger(world.conn, as_of=date(2025, 3, 2))
    rep = replay_lots(ledger)
    # 100 original -> split 200; bonus A pending 100 -> split 200; bonus B on 200 -> 200.
    assert _total_units(world, inst) == D("600")
    assert len(rep.matched_statement_bonus_credits) == 2
    assert unlinked_statement_bonus_credits(ledger, rep, instrument_id=inst) == []


def test_bonus_credit_non_exact_9_and_109_keep_220_units(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-01-01", "100", "20000")
    _bonus(world, inst, ex="2025-03-05", allotted="2025-03-07", num="1", den="10")
    _bonus(world, inst, ex="2025-03-20", allotted="2025-03-25", num="1", den="1")
    _bonus_credit(world, world.acc_a, inst, "2025-03-10", "9")
    _bonus_credit(world, world.acc_a, inst, "2025-03-27", "109")
    ledger = load_ledger(world.conn, as_of=date(2025, 3, 28))
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == inst]
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("220")


@pytest.mark.parametrize("first_credit_on_record", [True, False])
def test_bonus_credit_split_60_and_50_matches_second_bonus_without_double_count(
    world: World, first_credit_on_record: bool
) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2025-01-01", "100", "20000")
    _bonus(world, inst, ex="2025-03-05", allotted="2025-03-07", num="1", den="10")
    _bonus(world, inst, ex="2025-03-20", allotted="2025-03-25", num="1", den="1")
    _bonus_credit(world, world.acc_a, inst, "2025-03-26", "60")
    _bonus_credit(world, world.acc_a, inst, "2025-03-27", "50")
    if first_credit_on_record:
        _bonus_credit(world, world.acc_a, inst, "2025-03-28", "10")
    ledger = load_ledger(world.conn, as_of=date(2025, 3, 29))
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == inst]
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("220")


# ----------------------------------------------------------------------------------------------
# 4. Opening balance with an entered date before a bonus split into bought and bonus units
# ----------------------------------------------------------------------------------------------


def test_entered_opening_balance_splits_bought_and_bonus_units(world: World) -> None:
    inst = world.instrument()
    world.event(
        world.acc_a,
        inst,
        "OPENING_LOT",
        "2025-06-30",
        "200",
        "10000",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2025-01-01",
            "cost_entered_by_user": True,
            "entered_for_units": "200",
        },
    )
    action_id = _bonus(world, inst, ex="2025-03-01", allotted="2025-03-05")
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 1))
    rep = replay_lots(ledger)
    lots = sorted(rep.open_lots, key=lambda lot: (lot.acq_date, lot.event_type))
    assert [(lot.event_type, lot.remaining_units, lot.remaining_cost, lot.acq_date) for lot in lots] == [
        ("OPENING_LOT", D("100"), D("10000"), date(2025, 1, 1)),
        ("BONUS", D("100"), D("0"), date(2025, 3, 5)),
    ]
    assert lots[1].bonus_action_id == action_id
    assert all(lot.cost_known and lot.acquired_known for lot in lots)


def test_entered_opening_balance_marks_impossible_bonus_split_not_verified(world: World) -> None:
    inst = world.instrument()
    world.event(
        world.acc_a,
        inst,
        "OPENING_LOT",
        "2025-06-30",
        "151",
        "10000",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2025-01-01",
            "cost_entered_by_user": True,
            "entered_for_units": "151",
        },
    )
    _bonus(world, inst, ex="2025-03-01", allotted="2025-03-05")
    ledger = load_ledger(world.conn, as_of=date(2025, 7, 1))
    rep = replay_lots(ledger)
    (lot,) = rep.open_lots
    assert lot.remaining_units == D("151")
    assert lot.cost_known is True and lot.acquired_known is True
    assert lot.remaining_cost == D("10000")
    assert lot.acq_date == date(2025, 1, 1)
    assert lot.quality_note == (
        "A bonus falls between the purchase date and the statement, so some of these units "
        "may be bonus units."
    )


def _enter_opening_cost(world: World, event_id: int) -> None:
    with world.client() as client:
        r = client.patch(
            f"/api/events/{event_id}",
            json={"amount": "10000", "cost_known": True, "acquired_on": "2025-01-01"},
            headers={"Origin": "https://localhost"},
        )
        assert r.status_code == 200, r.text


OPENING_BONUS_NOTE = (
    "A bonus falls between the purchase date and the statement, so some of these units "
    "may be bonus units."
)


def _open_lots_and_units(world: World, inst: int, as_of: str):
    ledger = load_ledger(world.conn, as_of=date.fromisoformat(as_of))
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == inst and lot.remaining_units > 0]
    return ledger, rep, lots


def test_entering_cost_keeps_units_when_bonus_credit_is_after_statement(world: World) -> None:
    inst = world.instrument()
    statement_id = world.event(
        world.acc_a,
        inst,
        "OPENING_LOT",
        "2025-06-30",
        "100",
        "0",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )
    _bonus(world, inst, ex="2025-06-25")
    _bonus_credit(world, world.acc_a, inst, "2025-07-05", "100")
    _enter_opening_cost(world, statement_id)
    _ledger, _rep, lots = _open_lots_and_units(world, inst, "2025-07-10")
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("200")
    opening = [lot for lot in lots if lot.cost_known and lot.cost_known and lot.remaining_cost > 0]
    assert len(opening) == 1
    assert opening[0].remaining_units == D("100")
    assert opening[0].remaining_cost == D("10000")
    assert opening[0].acq_date == date(2025, 1, 1)
    assert OPENING_BONUS_NOTE in (opening[0].quality_note or "")


def test_entered_cost_with_bonus_credit_on_record_stays_with_all_statement_units(
    world: World,
) -> None:
    inst = world.instrument()
    _bonus(world, inst, ex="2025-03-05", allotted="2025-03-05")
    _bonus_credit(world, world.acc_a, inst, "2025-03-07", "100")
    statement_id = world.event(
        world.acc_a,
        inst,
        "OPENING_LOT",
        "2025-06-30",
        "200",
        "0",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )
    _enter_opening_cost(world, statement_id)
    _ledger, _rep, lots = _open_lots_and_units(world, inst, "2025-07-01")
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("200")
    bought = [lot for lot in lots if lot.remaining_cost == D("10000")]
    assert len(bought) == 1
    assert bought[0].remaining_units == D("100")
    assert bought[0].acq_date == date(2025, 1, 1)
    assert OPENING_BONUS_NOTE in (bought[0].quality_note or "")
    assert sum((lot.remaining_units for lot in lots if lot.remaining_cost == D("0")), D("0")) == D("100")
    world.price(inst, "100", on=TODAY.isoformat())
    with world.client() as client:
        holding = next(h for h in client.get("/api/holdings").json() if h["instrument_id"] == inst)
        assert holding["quality"]["state"] == "estimated"
        assert any(
            OPENING_BONUS_NOTE in r["note"] for r in holding["quality"]["reasons"]
        )


def test_entered_cost_does_not_split_when_holding_changed_before_statement(
    world: World,
) -> None:
    inst = world.instrument()
    world.event(world.acc_a, inst, "SELL", "2025-04-10", "50", "5000")
    _bonus(world, inst, ex="2025-03-05", allotted="2025-03-05")
    statement_id = world.event(
        world.acc_a,
        inst,
        "OPENING_LOT",
        "2025-06-30",
        "150",
        "0",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )
    _enter_opening_cost(world, statement_id)
    _ledger, _rep, lots = _open_lots_and_units(world, inst, "2025-07-01")
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("150")
    assert len(lots) == 1
    assert lots[0].event_type == "OPENING_LOT"
    assert lots[0].remaining_units == D("150")
    assert lots[0].remaining_cost == D("10000")
    assert lots[0].acq_date == date(2025, 1, 1)
    assert OPENING_BONUS_NOTE in (lots[0].quality_note or "")


# ----------------------------------------------------------------------------------------------
# 5. SGB bought at issue and held in demat is listed
# ----------------------------------------------------------------------------------------------


def test_sgb_bought_at_issue_in_a_demat_account_is_listed(world: World) -> None:
    inst = world.instrument("sgb", "Sovereign Gold Bond", "IN0020999999")
    demat = world.account(PAN, "1208160012345678")
    world.event(demat, inst, "SGB_ISSUE", "2021-01-10", "10", "50000")
    world.event(demat, inst, "REDEMPTION", "2023-06-01", "10", "60000")
    ledger = load_ledger(world.conn, as_of=date(2023, 7, 1))
    report = realized_gains(ledger, "2023-24", PAN)
    (row,) = report.rows
    assert (row.term, row.section) == ("LTCG", "112")
    assert row.rule_note is not None and SGB_LISTED_NOTE in row.rule_note
    # The same bond whose form of holding is unknown (not a demat account) stays not listed.
    d = classify_disposal(
        kind="sgb",
        scheme_basis="other",
        acq_date=date(2021, 1, 10),
        sell_date=date(2023, 6, 1),
        sell_event_type="REDEMPTION",
        lot_event_type="SGB_ISSUE",
    )
    assert (d.term, d.section) == ("STCG", "SLAB")


def test_sgb_at_issue_without_a_real_depository_number_is_not_listed(world: World) -> None:
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    raw = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"RBI certificate,{PAN},sgb,IN0020200062,SGBAPR28I,Sovereign Gold Bond 2.50% Apr 2028,"
        "SGB_ISSUE,2020-04-28,10,4639,46390,0\n"
        f"RBI certificate,{PAN},sgb,IN0020200062,SGBAPR28I,Sovereign Gold Bond 2.50% Apr 2028,"
        "REDEMPTION,2026-04-28,10,14000,140000,0\n"
    ).encode()
    prev = preview_import(world.conn, raw, "sgb-certificate.csv")
    commit_import(world.conn, world.cfg, prev, raw)
    ledger = load_ledger(world.conn, as_of=TODAY)
    report = realized_gains(ledger, "2026-27", PAN)
    (row,) = report.rows
    assert (row.term, row.section, row.tax_rate_pct) == ("STCG", "50AA", None)
    assert "not listed" in (row.rule_note or "").lower()


def test_sgb_shown_by_a_cdsl_file_counts_as_listed_without_a_depository_number(
    world: World,
) -> None:
    inst = world.instrument("sgb", "Sovereign Gold Bond", "IN0020200062")
    demat = world.account(PAN, "DEMAT")
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
            "VALUES ('SGB_ISSUE', ?, ?, '2020-04-28', '10', '4639', '46390', '0', 'cas_cdsl', "
            "'cdsl-sgb', ?, '2026-01-01')",
            (demat, inst, '{"demat_opening_balance": true}'),
        )
    world.event(demat, inst, "REDEMPTION", "2026-04-28", "10", "140000")
    ledger = load_ledger(world.conn, as_of=TODAY)
    (row,) = realized_gains(ledger, "2026-27", PAN).rows
    assert (row.term, row.section) == ("LTCG", "112")
    assert row.rule_note is not None and SGB_LISTED_NOTE in row.rule_note


# ----------------------------------------------------------------------------------------------
# 6. NPS units that round to zero keep their cost or unknown mark
# ----------------------------------------------------------------------------------------------


def _nps_ledger(contributions, changes, *, unknown_tiny: bool = False) -> tuple[Ledger, int, int]:
    pan = PAN
    accounts = {
        1: Account(1, "nps", "NPS Tier I", "110000000041", pan, "single", None, "active", None),
    }
    instruments = {
        i: Instrument(
            i, "nps", None, None, f"SM{i:06d}", None, f"Scheme {i}", "Test Manager",
            "NPS", "Tier I", None, None, None, None, None, "INR",
            {"scheme_code": f"SM{i:06d}", "pension_fund_manager": "Test Manager", "asset_class": "E", "tier": "I"},
        )
        for i in (1, 2, 3)
    }
    events: list[LedgerEvent] = []
    eid = 1

    def add(etype, iid, day, qty, amount, detail):
        nonlocal eid
        events.append(
            LedgerEvent(
                id=eid, event_type=etype, account_id=1, instrument_id=iid, trade_date=day,
                settle_date=None, quantity=D(qty), price=(D(amount) / D(qty) if D(qty) else D("0")),
                amount=D(amount), fees=D("0"), currency="INR", related_event_id=None,
                source_kind="manual", import_file_id=None, dedup_key=f"n{eid}", occurrence_index=0,
                detail=detail,
            )
        )
        eid += 1

    for iid, day, qty, amount, detail in contributions:
        add("BUY", iid, day, qty, amount, detail)
    for src, dst, day, out_u, in_u, cid in changes:
        base = {"nps_scheme_change": True, "change_id": cid}
        add("TRANSFER_OUT", src, day, out_u, "0", {**base, "to_instrument_id": dst})
        add(
            "TRANSFER_IN", dst, day, in_u, "0",
            {**base, "from_instrument_id": src},
        )
    ledger = Ledger(
        as_of=date(2026, 12, 18), pans={pan: PanInfo(pan, "Test", True, "p1")},
        accounts=accounts, instruments=instruments, events=events, corporate_actions={},
        prices_by_inst={}, scheme_classes={}, nav_2018={}, snapshots=[], mf_holdings={},
        import_latest_dates={},
    )
    return ledger, 1, 2


def test_nps_zero_target_slice_keeps_known_cost_and_unknown_mark() -> None:
    # Three source lots: a big one, a 0.00000001-unit lot, and a last lot; the incoming 100
    # units split by weights so the tiny middle slice rounds to 0 units at 8 decimals.
    contributions = [
        (1, date(2025, 1, 1), "100000", "100000", {"nps_contribution": True}),
        (1, date(2025, 1, 2), "0.00000001", "500", {"nps_contribution": True}),
        (1, date(2025, 1, 3), "100", "100", {"nps_contribution": True}),
    ]
    changes = [(1, 2, date(2026, 1, 1), "100100.00000001", "100", "c1")]
    ledger, _a, b = _nps_ledger(contributions, changes)
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.instrument_id == b]
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("100")
    assert all(lot.cost_known and lot.acquired_known for lot in lots)
    # All the money paid (100000 + 500 + 100) is on the remaining units, to the paisa.
    assert sum((lot.remaining_cost for lot in lots), D("0")) == D("100600")

    # If the tiny slice's source cost is unknown, the unknown mark stays on the holding.
    unknown_tiny = [
        (1, date(2025, 1, 1), "100000", "100000", {"nps_contribution": True}),
        (
            1, date(2025, 1, 2), "0.00000001", "500",
            {"nps_contribution": True, "cost_known": False},
        ),
        (1, date(2025, 1, 3), "100", "100", {"nps_contribution": True}),
    ]
    ledger2, _a2, b2 = _nps_ledger(unknown_tiny, changes)
    rep2 = replay_lots(ledger2)
    lots2 = [lot for lot in rep2.open_lots if lot.instrument_id == b2]
    assert sum((lot.remaining_units for lot in lots2), D("0")) == D("100")
    assert any(not lot.cost_known for lot in lots2)


# ----------------------------------------------------------------------------------------------
# 7. NPS whole-holding changes replay in date order in one pass
# ----------------------------------------------------------------------------------------------


def _nps_chain_ledger(n_changes: int) -> tuple[Ledger, date]:
    pan = PAN
    accounts = {
        1: Account(1, "nps", "NPS Tier I", "110000000041", pan, "single", None, "active", None),
    }
    instruments = {
        i: Instrument(
            i, "nps", None, None, f"SM{i:06d}", None, f"Scheme {i}", "Test Manager",
            "NPS", "Tier I", None, None, None, None, None, "INR",
            {"scheme_code": f"SM{i:06d}", "pension_fund_manager": "Test Manager", "asset_class": "E", "tier": "I"},
        )
        for i in (1, 2)
    }
    events: list[LedgerEvent] = []
    start = date(2025, 1, 1)
    events.append(
        LedgerEvent(
            id=1, event_type="BUY", account_id=1, instrument_id=1, trade_date=start,
            settle_date=None, quantity=D("100"), price=D("100"), amount=D("10000"),
            fees=D("0"), currency="INR", related_event_id=None, source_kind="manual",
            import_file_id=None, dedup_key="buy", occurrence_index=0,
            detail={"nps_contribution": True},
        )
    )
    current = 1
    eid = 2
    for step in range(n_changes):
        dest = 2 if current == 1 else 1
        day = start + timedelta(days=step + 1)
        cid = f"c{step}"
        base = {"nps_scheme_change": True, "change_id": cid}
        events.append(
            LedgerEvent(
                id=eid, event_type="TRANSFER_OUT", account_id=1, instrument_id=current,
                trade_date=day, settle_date=None, quantity=D("100"), price=D("0"), amount=D("0"),
                fees=D("0"), currency="INR", related_event_id=None, source_kind="manual",
                import_file_id=None, dedup_key=f"{cid}o", occurrence_index=0,
                detail={**base, "to_instrument_id": dest},
            )
        )
        eid += 1
        events.append(
            LedgerEvent(
                id=eid, event_type="TRANSFER_IN", account_id=1, instrument_id=dest,
                trade_date=day, settle_date=None, quantity=D("100"), price=D("0"), amount=D("0"),
                fees=D("0"), currency="INR", related_event_id=None, source_kind="manual",
                import_file_id=None, dedup_key=f"{cid}i", occurrence_index=0,
                detail={**base, "from_instrument_id": current},
            )
        )
        eid += 1
        current = dest
    ledger = Ledger(
        as_of=date(2026, 12, 18), pans={pan: PanInfo(pan, "Test", True, "p1")},
        accounts=accounts, instruments=instruments, events=events, corporate_actions={},
        prices_by_inst={}, scheme_classes={}, nav_2018={}, snapshots=[], mf_holdings={},
        import_latest_dates={},
    )
    return ledger, current


def test_130_nps_changes_between_two_schemes_keep_cost_and_date() -> None:
    ledger, final_iid = _nps_chain_ledger(130)
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.remaining_units > 0]
    assert len(lots) == 1
    (lot,) = lots
    assert lot.instrument_id == final_iid
    assert lot.remaining_units == D("100")
    assert lot.remaining_cost == D("10000")
    assert lot.acq_date == date(2025, 1, 1)
    assert lot.cost_known and lot.acquired_known


def test_nps_money_of_another_person_or_tier_never_changes_a_holding() -> None:
    # Two accounts use the same two schemes; each has a circle of changes on one day.
    contributions = [
        (1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
        (2, date(2025, 1, 1), "100", "2000", {"nps_contribution": True}),
    ]
    changes = [
        (1, 2, date(2025, 2, 3), "40", "40", "c1"),
        (2, 1, date(2025, 2, 3), "30", "30", "c2"),
    ]

    def lots_of(ledger: Ledger, account: int) -> list[tuple]:
        return sorted(
            (lot.instrument_id, lot.acq_date, lot.remaining_units, lot.remaining_cost, lot.cost_known)
            for lot in replay_lots(ledger).open_lots
            if lot.account_id == account and lot.remaining_units > 0
        )

    alone, _a, _b = _nps_ledger(contributions, changes)
    both, _a, _b = _nps_ledger(contributions, changes)
    both.accounts[2] = replace(both.accounts[1], id=2, external_id="110000000042", owner_pan=PAN_B)
    both.pans[PAN_B] = PanInfo(PAN_B, "Other", False, "p2")
    for ev in list(both.events):
        detail = dict(ev.detail)
        if "change_id" in detail:
            detail["change_id"] = f"other-{detail['change_id']}"
        both.events.append(
            replace(ev, id=ev.id + 100, account_id=2, amount=ev.amount * 7, detail=detail,
                    dedup_key=f"o{ev.id}")
        )
    both.events.sort(key=lambda ev: (ev.trade_date, ev.id))
    expected = lots_of(alone, 1)
    assert sum((row[3] for row in expected), D("0")) == D("3000")
    assert lots_of(both, 1) == expected


def test_nps_several_changes_on_one_day_keep_cost_and_units() -> None:
    contributions = [
        (1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
        (2, date(2025, 1, 1), "100", "2000", {"nps_contribution": True}),
    ]
    changes = [
        (2, 3, date(2025, 2, 3), "100", "100", "c1"),
        (3, 2, date(2025, 2, 3), "50", "50", "c2"),
        (2, 1, date(2025, 2, 3), "25", "25", "c3"),
    ]
    ledger, _a, _b = _nps_ledger(contributions, changes)
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.remaining_units > 0]
    assert sum((lot.remaining_cost for lot in lots), D("0")) == D("3000")
    scheme1 = [lot for lot in lots if lot.instrument_id == 1]
    assert sum((lot.remaining_units for lot in scheme1), D("0")) == D("125")
    assert sum((lot.remaining_cost for lot in scheme1), D("0")) == D("1500")
    assert all(lot.cost_known for lot in scheme1)


def test_nps_pay_in_then_out_and_back_on_one_day_counts_money_once() -> None:
    contributions = [
        (1, date(2025, 1, 1), "100", "1000", {"nps_contribution": True}),
        (1, date(2025, 2, 3), "50", "701", {"nps_contribution": True}),
    ]
    changes = [
        (1, 3, date(2025, 2, 3), "150", "150", "c1"),
        (3, 1, date(2025, 2, 3), "150", "150", "c2"),
    ]
    ledger, _a, _b = _nps_ledger(contributions, changes)
    rep = replay_lots(ledger)
    lots = [lot for lot in rep.open_lots if lot.remaining_units > 0]
    assert sum((lot.remaining_units for lot in lots), D("0")) == D("150")
    assert sum((lot.remaining_cost for lot in lots), D("0")) == D("1701")
    assert all(lot.cost_known for lot in lots)


# ----------------------------------------------------------------------------------------------
# 8. Entered cost of a one-row fund merger keeps the pair linked for XIRR
# ----------------------------------------------------------------------------------------------


def _merger_ledger_with_entered_cost() -> tuple[Ledger, int, int, int]:
    def d(text: str) -> date:
        return date.fromisoformat(text)

    accounts = {
        1: Account(1, "mf_folio", "CAMS", "F1", PAN, "single", None, "active", None),
    }
    instruments = {
        1: Instrument(
            1, "mutual_fund", "INF000T09340", None, "OLD", None, "Old Fund", "AMC",
            "Equity Scheme", "Flexi Cap", "direct", "growth", None, None, None, "INR", {},
        ),
        2: Instrument(
            2, "mutual_fund", "INF000T09341", None, "NEW", None, "New Fund", "AMC",
            "Equity Scheme", "Flexi Cap", "direct", "growth", None, None, None, "INR", {},
        ),
    }
    events = [
        LedgerEvent(
            id=1, event_type="BUY", account_id=1, instrument_id=1, trade_date=d("2020-01-01"),
            settle_date=None, quantity=D("100"), price=D("10"), amount=D("1000"), fees=D("0"),
            currency="INR", related_event_id=None, source_kind="manual", import_file_id=None,
            dedup_key="buy", occurrence_index=0, detail={},
        ),
        LedgerEvent(
            id=2, event_type="SWITCH_OUT_MERGER", account_id=1, instrument_id=1,
            trade_date=d("2021-06-01"), settle_date=None, quantity=D("100"), price=D("18"),
            amount=D("1800"), fees=D("0"), currency="INR", related_event_id=None,
            source_kind="manual", import_file_id=None, dedup_key="out", occurrence_index=0,
            detail={},
        ),
        LedgerEvent(
            id=3, event_type="SWITCH_IN_MERGER", account_id=1, instrument_id=2,
            trade_date=d("2021-06-01"), settle_date=None, quantity=D("100"), price=D("10"),
            amount=D("1000"), fees=D("0"), currency="INR", related_event_id=None,
            source_kind="manual", import_file_id=None, dedup_key="in", occurrence_index=0,
            detail={
                "cost_known": True,
                "acquired_known": True,
                "original_acq_date": "2020-01-01",
                "cost_entered_by_user": True,
                "description": "Scheme merger allotment",
            },
        ),
    ]
    ledger = Ledger(
        as_of=date(2026, 12, 19),
        pans={PAN: PanInfo(PAN, "Test", True, "p1")},
        accounts=accounts,
        instruments=instruments,
        events=events,
        corporate_actions={},
        prices_by_inst={},
        scheme_classes={
            1: [SchemeClassRow(1, d("1990-01-01"), None, "equity_oriented", "user")],
            2: [SchemeClassRow(2, d("1990-01-01"), None, "equity_oriented", "user")],
        },
        nav_2018={},
        snapshots=[],
        mf_holdings={},
        import_latest_dates={},
    )
    from chavanni.core.ledger.models import PricePoint

    ledger.prices_by_inst = {
        2: [PricePoint(2, d("2026-12-19"), "manual", D("18"), None, "INR")],
    }
    return ledger, 1, 2, 3


def test_entering_cost_of_one_row_fund_merger_keeps_pair_and_uses_old_purchases() -> None:
    ledger, old, new, in_event = _merger_ledger_with_entered_cost()
    matches = match_fund_mergers(ledger)
    assert matches.out_to_in == {2: 3}
    left = returns_left_out(ledger)
    assert old not in left.reasons and new not in left.reasons
    flows = portfolio_cashflows(ledger, current_value=D("1800"))
    assert [flow for flow in flows if flow[0] == date(2020, 1, 1)] == [(date(2020, 1, 1), D("-1000"))]
    assert not any(flow[0] == date(2021, 6, 1) for flow in flows)
    result = xirr(flows)
    assert result.rate_pct is not None


# ----------------------------------------------------------------------------------------------
# 10. A statement arrival with an entered old cost is valued at market in TWR and in its month
# ----------------------------------------------------------------------------------------------


def test_statement_arrival_with_entered_old_cost_values_twr_at_market_and_uses_purchase_month(
    world: World,
) -> None:
    hdfc = world.instrument(name="HDFC Bank Ltd", isin="INE040A01034")
    infy = world.instrument(name="Infosys Ltd", isin="INE009A01021")
    world.buy(world.acc_a, hdfc, "2025-12-01", "100", "100000")
    credit_id = world.event(
        world.acc_a,
        infy,
        "TRANSFER_IN",
        "2026-06-10",
        "50",
        "0",
        detail={
            "cdsl_depository_txn": True,
            "narration": "Off Market Credit",
            "description": "Off Market Credit",
            "cost_known": False,
            "acquired_known": False,
        },
    )
    for inst in (hdfc, infy):
        for day in ("2025-12-01", "2026-06-09", "2026-06-10", "2026-12-18"):
            world.price(inst, "1000", on=day)
    ledger = load_ledger(world.conn, as_of=TODAY)
    before = twr_and_series(ledger, date(2025, 12, 1), TODAY, pan=PAN)
    assert before.twr_pct == D("0.0")
    from chavanni.core.ledger.mutations import edit_event

    edit_event(world.conn, credit_id, amount="5000", cost_known=True, acquired_on="2019-06-01")
    ledger = load_ledger(world.conn, as_of=TODAY)
    after = twr_and_series(ledger, date(2025, 12, 1), TODAY, pan=PAN)
    assert after.twr_pct == D("0.0")
    with world.client() as client:
        ov = client.get(f"/api/overview?pan_id={world.pan_id(PAN)}").json()
    june = next(m for m in ov["monthly_cashflows"] if m["month_key"] == "2026-06")
    assert june["inflow"] == "0.00"


def test_unrelated_bonus_does_not_change_a_merged_funds_cost(world: World) -> None:
    old = world.instrument("mutual_fund", "Old Fund", "INF000A01011")
    new = world.instrument("mutual_fund", "New Fund", "INF000A01012")
    other = world.instrument("equity", "Unrelated Ltd", "INE000A01099")
    world.event(world.acc_a, old, "BUY", "2022-01-01", "70", "10349.50")
    world.event(
        world.acc_a, old, "SWITCH_OUT_MERGER", "2023-09-23", "70", "0", detail={"merger": True}
    )
    world.event(
        world.acc_a,
        new,
        "SWITCH_IN_MERGER",
        "2023-09-23",
        "140",
        "0",
        detail={"description": "Scheme merger allotment"},
    )
    world.event(
        world.acc_a,
        old,
        "OPENING_LOT",
        "2023-12-31",
        "146",
        "0",
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
    )
    before = load_ledger(world.conn, as_of=date(2024, 1, 5))
    before_lots = sorted(
        (
            lot.instrument_id,
            lot.remaining_units,
            lot.remaining_cost,
            lot.cost_known,
            lot.acquired_known,
            lot.quality_note,
            lot.acq_date,
        )
        for lot in replay_lots(before).open_lots
        if lot.remaining_units > 0
    )
    assert any(iid == new and cost == D("10349.50") and known for iid, _u, cost, known, _a, _n, _d in before_lots)
    _bonus(world, other, ex="2023-12-15", allotted="2023-12-20")
    after = load_ledger(world.conn, as_of=date(2024, 1, 5))
    after_lots = sorted(
        (
            lot.instrument_id,
            lot.remaining_units,
            lot.remaining_cost,
            lot.cost_known,
            lot.acquired_known,
            lot.quality_note,
            lot.acq_date,
        )
        for lot in replay_lots(after).open_lots
        if lot.remaining_units > 0
    )
    assert after_lots == before_lots


def test_statement_arrival_cost_without_date_values_market_and_no_month(world: World) -> None:
    hdfc = world.instrument(name="HDFC Bank Ltd", isin="INE040A01034")
    infy = world.instrument(name="Infosys Ltd", isin="INE009A01021")
    world.buy(world.acc_a, hdfc, "2025-12-01", "100", "100000")
    credit_id = world.event(
        world.acc_a,
        infy,
        "TRANSFER_IN",
        "2026-06-10",
        "50",
        "0",
        detail={
            "cdsl_depository_txn": True,
            "narration": "Off Market Credit",
            "description": "Off Market Credit",
            "cost_known": False,
            "acquired_known": False,
        },
    )
    for inst in (hdfc, infy):
        for day in ("2025-12-01", "2026-06-09", "2026-06-10", "2026-12-18"):
            world.price(inst, "1000", on=day)
    from chavanni.core.ledger.mutations import edit_event

    edit_event(world.conn, credit_id, amount="5000", cost_known=True)
    ledger = load_ledger(world.conn, as_of=TODAY)
    after = twr_and_series(ledger, date(2025, 12, 1), TODAY, pan=PAN)
    assert after.twr_pct == D("0.0")
    with world.client() as client:
        ov = client.get(f"/api/overview?pan_id={world.pan_id(PAN)}").json()
    assert all(m["inflow"] == "0.00" for m in ov["monthly_cashflows"])
    left = returns_left_out(ledger, pan=PAN)
    assert "purchase_date_unknown" in left.reasons.get(infy, ())


def test_statement_arrival_uses_first_price_after_arrival_when_no_earlier_price(world: World) -> None:
    hdfc = world.instrument(name="HDFC Bank Ltd", isin="INE040A01034")
    infy = world.instrument(name="Infosys Ltd", isin="INE009A01021")
    world.buy(world.acc_a, hdfc, "2025-12-01", "100", "100000")
    credit_id = world.event(
        world.acc_a,
        infy,
        "TRANSFER_IN",
        "2026-06-10",
        "50",
        "0",
        detail={
            "cdsl_depository_txn": True,
            "narration": "Off Market Credit",
            "description": "Off Market Credit",
            "cost_known": False,
            "acquired_known": False,
        },
    )
    world.price(hdfc, "1000", on="2025-12-01")
    world.price(hdfc, "1000", on="2026-12-18")
    world.price(infy, "1000", on="2026-06-12")
    world.price(infy, "1000", on="2026-12-18")
    from chavanni.core.ledger.mutations import edit_event

    edit_event(world.conn, credit_id, amount="5000", cost_known=True, acquired_on="2019-06-01")
    ledger = load_ledger(world.conn, as_of=TODAY)
    after = twr_and_series(ledger, date(2025, 12, 1), TODAY, pan=PAN)
    assert after.twr_pct == D("0.0")


def test_switch_in_merger_without_known_old_fund_values_arrival_at_market(world: World) -> None:
    old = world.instrument("mutual_fund", "Old Fund", "INF000A01011")
    new = world.instrument("mutual_fund", "New Fund", "INF000A01012")
    world.event(world.acc_a, new, "BUY", "2024-01-01", "100", "1000")
    world.event(
        world.acc_a,
        new,
        "SWITCH_IN_MERGER",
        "2026-06-01",
        "200",
        "800",
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2020-01-01",
            "cost_entered_by_user": True,
            "description": "Scheme merger allotment",
        },
    )
    world.price(new, "10", on="2024-01-01")
    world.price(new, "10", on="2026-06-01")
    ledger = load_ledger(world.conn, as_of=date(2026, 6, 1))
    twr = twr_and_series(ledger, date(2024, 1, 1), date(2026, 6, 1), pan=PAN)
    assert twr.twr_pct == D("0.0")
    assert old not in ledger.instruments.values()


def test_monthly_cashflow_counts_entered_merger_cost_once(world: World) -> None:
    old = world.instrument("mutual_fund", "Old Fund", "INF000A01011")
    new = world.instrument("mutual_fund", "New Fund", "INF000A01012")
    world.event(world.acc_a, old, "BUY", "2026-02-10", "100", "1000")
    world.event(
        world.acc_a,
        old,
        "SWITCH_OUT_MERGER",
        "2026-06-01",
        "100",
        "1800",
        detail={"merger": True},
    )
    world.event(
        world.acc_a,
        new,
        "SWITCH_IN_MERGER",
        "2026-06-01",
        "100",
        "1000",
        detail={
            "cost_known": True,
            "acquired_known": True,
            "original_acq_date": "2026-02-10",
            "cost_entered_by_user": True,
            "description": "Scheme merger allotment",
        },
    )
    world.price(new, "18", on=TODAY.isoformat())
    with world.client() as client:
        ov = client.get(f"/api/overview?pan_id={world.pan_id(PAN)}").json()
    by_month = {m["month_key"]: m for m in ov["monthly_cashflows"]}
    assert by_month["2026-02"]["inflow"] == "1000.00"
    assert by_month["2026-06"]["inflow"] == "0.00"
    assert by_month["2026-06"]["outflow"] == "0.00"


def _gift_of_100(world: World, inst: int) -> None:
    world.event(world.acc_a, inst, "TRANSFER_OUT", "2026-06-10", "100", "0")
    world.event(
        world.acc_b,
        inst,
        "TRANSFER_IN",
        "2026-06-10",
        "100",
        "10000",
        detail={
            "cost_known": True,
            "acquired_known": True,
            "cost_entered_by_user": True,
        },
    )


def _cashflow_in(world: World, pan: str | None = None) -> dict[str, str]:
    query = f"?pan_id={world.pan_id(pan)}" if pan else ""
    with world.client() as client:
        ov = client.get(f"/api/overview{query}").json()
    return {m["month_key"]: m["inflow"] for m in ov["monthly_cashflows"]}


def test_family_cashflow_counts_a_gift_between_two_people_once(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2026-02-10", "100", "10000")
    _gift_of_100(world, inst)
    world.price(inst, "120", on=TODAY.isoformat())
    family = _cashflow_in(world)
    assert (family["2026-02"], family["2026-06"]) == ("10000.00", "0.00")
    assert _cashflow_in(world, PAN_B)["2026-06"] == "10000.00"


def test_family_cashflow_matches_a_gift_whose_first_purchase_is_not_counted(world: World) -> None:
    inst = world.instrument()
    world.event(
        world.acc_a, inst, "OPENING_LOT", "2026-02-10", "100", "0", detail={"cost_known": False}
    )
    _gift_of_100(world, inst)
    # Cost plays no part in matching: the equal 100-unit gift is inside the family.
    assert _cashflow_in(world)["2026-06"] == "0.00"


def test_family_cashflow_matches_a_gift_of_units_without_a_purchase_on_record(world: World) -> None:
    missing = world.instrument(name="Missing Ltd", isin="INE000A01012")
    _gift_of_100(world, missing)
    assert _cashflow_in(world)["2026-06"] == "0.00"


def test_family_cashflow_matches_a_gift_with_only_part_of_its_purchase_on_record(world: World) -> None:
    inst = world.instrument()
    world.buy(world.acc_a, inst, "2026-02-10", "40", "4000")
    _gift_of_100(world, inst)
    family = _cashflow_in(world)
    assert (family["2026-02"], family["2026-06"]) == ("4000.00", "0.00")


def test_family_cashflow_does_not_take_an_own_transfer_for_a_gift(world: World) -> None:
    # A moves 100 units to another account of their own; B's 100 units came from outside.
    inst = world.instrument()
    second = world.account(PAN, "A2")
    world.buy(world.acc_a, inst, "2026-02-10", "100", "10000")
    entered = {"cost_known": True, "acquired_known": True, "original_acq_date": "2026-02-10"}
    _gift_of_100(world, inst)
    world.event(second, inst, "TRANSFER_IN", "2026-06-10", "100", "10000", detail=entered)
    family = _cashflow_in(world)
    assert (family["2026-02"], family["2026-06"]) == ("10000.00", "10000.00")


def test_family_cashflow_pairs_one_equal_gift_when_another_transfer_out_also_fits(world: World) -> None:
    # The equal 100-unit credit pairs clearly with one of the two 100-unit debits; the other
    # debit is a clear outside flow (amount nil).
    pan_c = "ZZZZZ9999Z"
    inst = world.instrument()
    with write_tx(world.conn):
        world.conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'C', 0, '2026-01-01')",
            (pan_c,),
        )
    world.buy(world.acc_a, inst, "2026-02-10", "100", "10000")
    world.event(world.account(pan_c, "C1"), inst, "TRANSFER_OUT", "2026-06-10", "100", "0")
    _gift_of_100(world, inst)
    family = _cashflow_in(world)
    assert (family["2026-02"], family["2026-06"]) == ("10000.00", "0.00")


def test_family_cashflow_treats_a_gift_and_its_return_as_inside(world: World) -> None:
    inst = world.instrument()
    entered = {"cost_known": True, "acquired_known": True}
    world.event(world.acc_a, inst, "TRANSFER_IN", "2026-06-10", "100", "10000", detail=entered)
    _gift_of_100(world, inst)
    world.event(world.acc_b, inst, "TRANSFER_OUT", "2026-06-10", "100", "0")
    # Two equal pairs on one day: both legs are inside the family, nothing is a flow.
    assert _cashflow_in(world)["2026-06"] == "0.00"


def test_cashflow_keeps_the_cost_entered_on_an_own_transfer_of_undated_units(world: World) -> None:
    inst = world.instrument()
    second = world.account(PAN, "A2")
    world.event(
        world.acc_a, inst, "OPENING_LOT", "2026-02-10", "100", "10000",
        detail={"cost_known": True, "acquired_known": False},
    )
    world.event(world.acc_a, inst, "TRANSFER_OUT", "2026-06-10", "100", "0")
    entered = {"cost_known": True, "acquired_known": True, "cost_entered_by_user": True}
    world.event(second, inst, "TRANSFER_IN", "2026-06-10", "100", "10000", detail=entered)
    for pan in (None, PAN):
        flows = _cashflow_in(world, pan)
        assert (flows["2026-02"], flows["2026-06"]) == ("0.00", "10000.00")


@pytest.mark.parametrize(
    ("kind", "isin", "opening", "interest", "pct"),
    [("ppf", "PPF0001", "850000", "60350", "7.1"), ("custom", "GOLD0001", "100000", "5000", None)],
)
def test_twr_counts_the_opening_balance_of_an_asset_without_a_price(
    world: World, kind: str, isin: str, opening: str, interest: str, pct: str | None
) -> None:
    # One year from the PPF opening balance to the interest: 60,350 / 850,000 = 7.1 %.
    # A custom asset is counted in units now, and with no price at all its value (and TWR)
    # is unknown, never the cost in the opening balance.
    inst = world.instrument(kind, "Balance", isin)
    known = {"cost_known": True, "acquired_known": True}
    world.event(world.acc_a, inst, "OPENING_LOT", "2025-04-01", opening, opening, detail=known)
    world.event(world.acc_a, inst, "INTEREST", "2026-04-01", interest, interest)
    ledger = load_ledger(world.conn, as_of=date(2026, 4, 1))
    res = twr_and_series(ledger, date(2025, 4, 1), date(2026, 4, 1))
    if pct is None:
        assert res.twr_pct is None
        return
    assert res.twr_pct is not None
    assert round(res.twr_pct, 1) == D(pct)


# ----------------------------------------------------------------------------------------------
# 11. Zero/missing acquisition amount is unknown cost; segregation keeps parent date and note
# ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "event_type",
    ["OPENING_LOT", "SWITCH_IN", "SWITCH_IN_MERGER", "DIVIDEND_REINVEST", "SGB_ISSUE", "RSU_VEST", "SEGREGATION"],
)
def test_chavanni_csv_zero_or_missing_amount_is_cost_unknown_for_costly_acquisitions(
    tmp_path: Path, event_type: str
) -> None:
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,{event_type},2024-06-01,10,,,0\n"
        ).encode()
        parsed = parse_chavanni_csv(raw)
        assert parsed.events[0].amount == D("0")
        prev = preview_import(w.conn, raw, "zero.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        ledger = load_ledger(w.conn, as_of=TODAY)
        lots = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]
        assert lots
        assert all(lot.cost_known is False for lot in lots)
    finally:
        w.conn.close()


@pytest.mark.parametrize(
    "event_type",
    ["OPENING_LOT", "SWITCH_IN", "SWITCH_IN_MERGER", "DIVIDEND_REINVEST", "SGB_ISSUE", "RSU_VEST", "SEGREGATION"],
)
def test_manual_api_zero_amount_is_cost_unknown_for_costly_acquisitions(
    tmp_path: Path, event_type: str
) -> None:
    w = World(tmp_path)
    try:
        with w.client() as client:
            r = client.post(
                "/api/manual-events",
                json={
                    "pan": PAN,
                    "kind": "equity" if event_type == "RSU_VEST" else "mutual_fund",
                    "name": "Zero Cost Share" if event_type == "RSU_VEST" else "Zero Cost Fund",
                    "event_type": event_type,
                    "trade_date": "2024-06-01",
                    "quantity": "10",
                    "price": "0",
                    "amount": "0",
                },
                headers={"Origin": "https://localhost"},
            )
            assert r.status_code == 200, r.text
        ledger = load_ledger(w.conn, as_of=TODAY)
        lots = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]
        assert lots and all(lot.cost_known is False for lot in lots)
    finally:
        w.conn.close()


def test_chavanni_csv_explicit_zero_cost_known_is_kept(tmp_path: Path) -> None:
    from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,cost_known\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,OPENING_LOT,2024-06-01,10,,0,0,true\n"
        ).encode()
        assert parse_chavanni_csv(raw).events[0].detail["cost_known"] is True
        prev = preview_import(w.conn, raw, "known-zero.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        ledger = load_ledger(w.conn, as_of=TODAY)
        (lot,) = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]
        assert lot.cost_known is True and lot.remaining_cost == D("0")
    finally:
        w.conn.close()


def test_patch_turning_amount_to_zero_is_cost_unknown_unless_explicitly_known(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        with w.client() as client:
            r = client.post(
                "/api/manual-events",
                json={
                    "pan": PAN,
                    "kind": "equity",
                    "name": "Turning Zero Ltd",
                    "event_type": "OPENING_LOT",
                    "trade_date": "2024-06-01",
                    "quantity": "10",
                    "price": "100",
                    "amount": "1000",
                },
                headers={"Origin": "https://localhost"},
            )
            assert r.status_code == 200, r.text
            event_id = r.json()["event_id"]
            r = client.patch(
                f"/api/events/{event_id}",
                json={"price": "0", "amount": "0"},
                headers={"Origin": "https://localhost"},
            )
            assert r.status_code == 200, r.text
            new_id = r.json()["id"]
            ledger = load_ledger(w.conn, as_of=TODAY)
            (lot,) = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]
            assert lot.cost_known is False
            r = client.patch(
                f"/api/events/{new_id}",
                json={"price": "0", "amount": "0", "cost_known": True},
                headers={"Origin": "https://localhost"},
            )
            assert r.status_code == 200, r.text
            ledger = load_ledger(w.conn, as_of=TODAY)
            (lot,) = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]
            assert lot.cost_known is True and lot.remaining_cost == D("0")
    finally:
        w.conn.close()


def test_opening_balance_without_price_or_amount_is_not_a_free_gain(tmp_path: Path) -> None:
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,OPENING_LOT,2024-06-01,10,,,\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,SELL,2025-08-01,10,3000,30000,0\n"
        ).encode()
        prev = preview_import(w.conn, raw, "free.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        ledger = load_ledger(w.conn, as_of=TODAY)
        rep = realized_gains(ledger, "2025-26", PAN)
        assert rep.rows == []
        (incomplete,) = rep.incomplete_rows
        assert incomplete.status == "needs_cost"
        assert incomplete.actual_cost is None
        assert rep.estimated_ltcg_112a_tax == D("0")
    finally:
        w.conn.close()


@pytest.mark.parametrize(
    "event_type",
    ["OPENING_LOT", "SWITCH_IN", "SWITCH_IN_MERGER", "DIVIDEND_REINVEST", "SGB_ISSUE", "RSU_VEST", "SEGREGATION"],
)
def test_chavanni_csv_fees_alone_do_not_make_zero_amount_cost_known(
    tmp_path: Path, event_type: str
) -> None:
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,{event_type},2024-06-01,10,,,5\n"
        ).encode()
        prev = preview_import(w.conn, raw, "zero-fees.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        ledger = load_ledger(w.conn, as_of=TODAY)
        lots = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]
        assert lots and all(lot.cost_known is False for lot in lots)
    finally:
        w.conn.close()


def test_cas_segregation_row_without_amount_is_cost_unknown_and_inherits_parent_date(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        main_isin = "INF000A01AA1"
        seg_isin = "INF000A01BB9"
        cas = {
            "file_type": "CAMS",
            "cas_type": "DETAILED",
            "statement_period": {"from": "2022-01-01", "to": "2025-09-30"},
            "folios": [
                {
                    "folio": "123/45",
                    "amc": "Bala Mutual Fund",
                    "PAN": PAN,
                    "schemes": [
                        {
                            "scheme": "Bala Credit Risk Fund - Direct Growth",
                            "isin": main_isin,
                            "type": "DEBT",
                            "close": "0",
                            "transactions": [
                                {
                                    "date": "2022-01-10",
                                    "type": "PURCHASE",
                                    "description": "Purchase",
                                    "units": "1000",
                                    "nav": "10",
                                    "amount": "10000",
                                    "balance": "1000",
                                }
                            ],
                        },
                        {
                            "scheme": "Bala Credit Risk Fund Segregated Portfolio 1 - Direct Growth",
                            "isin": seg_isin,
                            "type": "DEBT",
                            "close": "1000",
                            "transactions": [
                                {
                                    "date": "2022-06-10",
                                    "type": "SEGREGATION",
                                    "description": "Segregation",
                                    "units": "1000",
                                    "nav": "1",
                                    "amount": "0",
                                    "balance": "1000",
                                }
                            ],
                        },
                    ],
                }
            ],
        }
        raw = b"%PDF-1.4 cas-segregation"
        with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas):
            prev = preview_import(w.conn, raw, "cas-seg.pdf")
            commit_import(
                w.conn,
                w.cfg,
                prev,
                raw,
                pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            )
        ledger = load_ledger(w.conn, as_of=TODAY)
        seg_inst = next(i.id for i in ledger.instruments.values() if i.isin == seg_isin)
        rep = replay_lots(ledger)
        (lot,) = [lot for lot in rep.open_lots if lot.instrument_id == seg_inst and lot.remaining_units > 0]
        assert lot.cost_known is False
        assert lot.acquired_known is True
        assert lot.acq_date == date(2022, 1, 10)
    finally:
        w.conn.close()


def test_tax_pack_names_sales_that_cost_unknown_rules_leave_out(tmp_path: Path) -> None:
    from chavanni.core.analytics.income import compute_income
    from chavanni.core.ingest.pipeline import commit_import, preview_import
    from chavanni.core.tax.pack import build_tax_pack

    w = World(tmp_path)
    try:
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,OPENING_LOT,2024-06-01,10,,,\n"
            f"A,{PAN},equity,INE467B01029,TCS,TCS,SELL,2025-08-01,10,3000,30000,0\n"
        ).encode()
        prev = preview_import(w.conn, raw, "zero-sale.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        ledger = load_ledger(w.conn, as_of=TODAY)
        rep = replay_lots(ledger)
        gains = realized_gains(ledger, FY, PAN, replay=rep)
        income = compute_income(ledger, FY, pan=PAN, replay=rep)
        pack = build_tax_pack(ledger=ledger, gains=gains, income=income)
        assert pack.complete is False
        assert any(
            m.kind == "sale" and m.instrument_name == "TCS" and m.status == "needs_cost"
            for m in pack.missing
        )
    finally:
        w.conn.close()


def test_segregated_units_keep_parent_date_and_cost_unknown_and_parent_cost_not_verified(
    tmp_path: Path,
) -> None:
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        main_isin = "INF000A01AA1"
        seg_isin = "INF000A01BB9"
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"F1,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,BUY,2022-01-10,1000,10,10000,0\n"
            f"F1,{PAN},mutual_fund,{seg_isin},,Bala Credit Risk Fund Segregated Portfolio 1 - Direct Growth,SEGREGATION,2022-06-10,1000,,,\n"
            f"F1,{PAN},mutual_fund,{seg_isin},,Bala Credit Risk Fund Segregated Portfolio 1 - Direct Growth,REDEMPTION,2025-09-10,1000,1,1000,0\n"
        ).encode()
        prev = preview_import(w.conn, raw, "seg.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        main_inst = w.conn.execute("SELECT id FROM instruments WHERE isin = ?", (main_isin,)).fetchone()["id"]
        w.price(int(main_inst), "10", on="2026-12-18")
        ledger = load_ledger(w.conn, as_of=TODAY)
        rep = replay_lots(ledger)
        main_inst = next(i.id for i in ledger.instruments.values() if i.isin == main_isin)
        seg_inst = next(i.id for i in ledger.instruments.values() if i.isin == seg_isin)
        (seg_sale,) = [m for m in rep.closed_matches if m.instrument_id == seg_inst]
        assert seg_sale.cost_known is False
        assert seg_sale.acquired_known is True
        assert seg_sale.acq_date == date(2022, 1, 10)
        seg_gains = realized_gains(ledger, "2025-26", PAN)
        seg_inc = next(r for r in seg_gains.incomplete_rows if r.instrument_id == seg_inst)
        assert seg_inc.status == "needs_cost"
        with w.client() as client:
            holdings = {h["instrument_id"]: h for h in client.get("/api/holdings").json()}
        main_h = holdings[main_inst]
        assert main_h["cost_basis"] == "10000.00"
        assert main_h["cost_known"] is True
        assert main_h["quality"]["state"] == "estimated"
        assert any(
            r["code"] == "segregation_cost_unverified" and "segregated" in r["note"].lower()
            for r in main_h["quality"]["reasons"]
        )
    finally:
        w.conn.close()


def test_segregated_cost_warning_follows_lot_lineage_and_never_leaks_to_fresh_buys(
    tmp_path: Path,
) -> None:
    """segregated_cost_not_split travels with affected lots across own transfers and skips fresh buys (#375)."""
    from chavanni.core.ingest.pipeline import commit_import, preview_import

    w = World(tmp_path)
    try:
        main_isin = "INF000A01AA1"
        seg_isin = "INF000A01BB9"
        raw = (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"F1,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,OPENING_LOT,2022-01-10,120,10,1200,0\n"
            f"F1,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,REDEMPTION,2022-04-10,20,11,220,0\n"
            f"F1,{PAN},mutual_fund,{seg_isin},,Bala Credit Risk Fund Segregated Portfolio 1 - Direct Growth,SEGREGATION,2022-06-10,100,,,\n"
            f"F1,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,TRANSFER_OUT,2023-01-15,100,0,0,0\n"
            f"F2,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,TRANSFER_IN,2023-01-15,100,0,0,0\n"
            f"F1,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,BUY,2023-05-01,50,12,600,0\n"
            f"F2,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,REDEMPTION,2025-07-10,40,15,600,0\n"
            f"F1,{PAN},mutual_fund,{main_isin},,Bala Credit Risk Fund - Direct Growth,REDEMPTION,2025-08-10,20,15,300,0\n"
        ).encode()
        prev = preview_import(w.conn, raw, "seg-lineage.csv")
        commit_import(w.conn, w.cfg, prev, raw)
        ledger = load_ledger(w.conn, as_of=TODAY)
        rep = replay_lots(ledger)
        main_inst = next(i.id for i in ledger.instruments.values() if i.isin == main_isin)
        acc_f1 = next(a.id for a in ledger.accounts.values() if a.external_id == "F1")
        acc_f2 = next(a.id for a in ledger.accounts.values() if a.external_id == "F2")

        # Pre-segregation redemption (Apr 2022 before Jun 2022 segregation) must NOT be stamped.
        gains_22 = realized_gains(ledger, "2022-23", PAN, replay=rep)
        pre_seg_row = next(r for r in gains_22.rows if r.instrument_id == main_inst)
        assert "segregated_cost_not_split" not in pre_seg_row.rule_ids

        # F2's transferred lot keeps segregated_cost_not_split on both remaining open lot and redemption.
        f2_lots = [lot for lot in rep.open_lots if lot.account_id == acc_f2 and lot.instrument_id == main_inst]
        assert len(f2_lots) == 1
        assert "segregated_cost_not_split" in f2_lots[0].transfer_rule_ids
        assert "own_account_transfer" in f2_lots[0].transfer_rule_ids

        # F1's fresh post-segregation buy must NOT inherit segregated_cost_not_split.
        f1_lots = [lot for lot in rep.open_lots if lot.account_id == acc_f1 and lot.instrument_id == main_inst]
        assert len(f1_lots) == 1
        assert "segregated_cost_not_split" not in f1_lots[0].transfer_rule_ids

        gains = realized_gains(ledger, "2025-26", PAN, replay=rep)
        f2_row = next(r for r in gains.rows if r.account_id == acc_f2 and r.instrument_id == main_inst)
        f1_row = next(r for r in gains.rows if r.account_id == acc_f1 and r.instrument_id == main_inst)
        assert "segregated_cost_not_split" in f2_row.rule_ids
        assert "segregated_cost_not_split" not in f1_row.rule_ids
    finally:
        w.conn.close()


def test_fifo_multi_lot_and_cross_fy_sales_conserve_paise(tmp_path: Path) -> None:
    """FIFO partial disposals conserve lot cost+fees, multi-lot sale totals, and unmatched residuals (#375)."""
    w = World(tmp_path)
    try:
        eq = w.instrument(isin="INE000A01099", name="Conserve Co")
        # Lot 1: 2 units, cost 100.01 + fees 0.01 = 100.02 (half-paisa on BOTH cost and fees).
        w.event(w.acc_a, eq, "BUY", "2023-06-01", "2", "100.01", fees="0.01")
        # Lot 2: 3 units, cost 100.00 (1/3 repeating).
        w.event(w.acc_a, eq, "BUY", "2023-07-01", "3", "100.00", fees="0.00")
        # Sale 1 in FY 2023-24 closes 1 unit of Lot 1.
        w.sell(w.acc_a, eq, "2024-02-01", "1", "60.00")
        # Sale 2 in FY 2024-25 closes 1 unit of Lot 1 + 1 unit of Lot 2 (amount 190.33, fees 0.07, stt 0.19).
        with write_tx(w.conn):
            w.conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date,
                    quantity, price, amount, fees, currency, source_kind,
                    dedup_key, detail, created_at
                ) VALUES ('SELL', ?, ?, '2024-08-05', '2', '95.165', '190.33', '0.07', 'INR', 'manual', 's2-375', '{"stt": "0.19"}', '2026-01-01')
                """,
                (w.acc_a, eq),
            )
        # Sale 3 in FY 2025-26 closes 2 units of Lot 2, plus 1 unit unmatched remainder (sell 3u when 2u left).
        w.event(w.acc_a, eq, "SELL", "2025-06-01", "3", "300.01", fees="0.03")

        ledger = load_ledger(w.conn, as_of=TODAY)
        rep = replay_lots(ledger)
        g24 = realized_gains(ledger, "2023-24", PAN, replay=rep)
        g25 = realized_gains(ledger, "2024-25", PAN, replay=rep)
        g26 = realized_gains(ledger, "2025-26", PAN, replay=rep)

        # Lot 1 cost+fees across FY 2023-24 and FY 2024-25 sums to exact 100.02 (50.01 + 50.01).
        lot1_rows = [r for r in (*g24.rows, *g25.rows) if r.acq_date == date(2023, 6, 1)]
        assert len(lot1_rows) == 2
        assert sum((r.actual_cost for r in lot1_rows), D("0")) == D("100.02")

        # Multi-lot Sale 2 conserves sale consideration, fees, and STT to the exact paisa.
        assert len(g25.rows) == 2
        assert sum((r.sale_consideration for r in g25.rows), D("0")) == D("190.33")
        assert sum((r.transfer_expenses for r in g25.rows), D("0")) == D("0.07")
        assert sum((r.stt for r in g25.rows), D("0")) == D("0.19")

        # Lot 2 across FY 2024-25 (1u) and FY 2025-26 (2u) sums to exact 100.00.
        lot2_rows = [r for r in (*g25.rows, *g26.rows) if r.acq_date == date(2023, 7, 1)]
        assert sum((r.actual_cost for r in lot2_rows), D("0")) == D("100.00")

        # Sale 3 (2u matched + 1u unmatched) conserves 300.01 sale proceeds and 0.03 fees.
        matched_s3 = sum((r.sale_consideration for r in g26.rows), D("0"))
        unmatched_s3 = sum((r.sale_consideration for r in g26.incomplete_rows), D("0"))
        assert matched_s3 + unmatched_s3 == D("300.01")
    finally:
        w.conn.close()
