"""A later sale depends on same-day matching for the same person and share, through actions.

See docs/tax-rules.md#intraday-speculative and #corporate-actions-and-transfers.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ca_world import PAN_A, PAN_B, World
from chavanni.core import clock
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.account_links import set_account_link
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.tax.gains import realized_gains

D = Decimal
FY = "2024-25"
TODAY = date(2026, 12, 10)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.conn.close()


def _same_day_trade(w: World, account: int, instrument: int, day: str) -> None:
    w.buy(account, instrument, day, "20", "20000")
    w.sell(account, instrument, day, "20", "24000")


def _action(w: World, kind: str, source: int, target: int, ex: str, *, share: str | None = None) -> None:
    kwargs: dict[str, object] = {
        "instrument_id": source,
        "action_kind": kind,
        "ex_date": ex,
        "ratio_num": "1",
        "ratio_den": "1",
        "new_instrument_id": target,
    }
    if share is not None:
        kwargs["new_cost_pct"] = share
    create_action(w.conn, parse_draft(**kwargs))


def _sale_row(w: World, instrument: int, sale_day: str, pan: str = PAN_A):
    rep = realized_gains(load_ledger(w.conn, as_of=TODAY), FY, pan)
    rows = [r for r in rep.rows if r.instrument_id == instrument and r.sell_date == date.fromisoformat(sale_day)]
    assert len(rows) == 1, rep.rows
    return rep, rows[0]


def test_same_day_match_on_old_company_marks_sale_after_merger(world: World) -> None:
    old = world.instrument(name="Old Ltd", isin="INE000A01011")
    new = world.instrument(name="New Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-15", "100", "50000")
    _same_day_trade(world, world.acc_a, old, "2024-05-01")
    _action(world, "MERGER", old, new, "2024-07-01")
    world.sell(world.acc_a, new, "2024-08-05", "100", "200000")
    rep, row = _sale_row(world, new, "2024-08-05")
    assert row.gain == D("150000.00") and row.section == "112A"
    assert "speculative_same_day" in row.rule_ids
    assert row.rule_evidence == "unverified"
    assert rep.estimated_ltcg_112a_tax == D("3125.00")


def test_same_day_match_on_parent_marks_resulting_company_sale_after_demerger(world: World) -> None:
    parent = world.instrument(name="Parent Ltd", isin="INE000A01011")
    child = world.instrument(name="Child Ltd", isin="INE000A01012")
    world.buy(world.acc_a, parent, "2020-01-15", "100", "50000")
    _same_day_trade(world, world.acc_a, parent, "2024-05-01")
    _action(world, "DEMERGER", parent, child, "2024-07-01", share="40")
    world.sell(world.acc_a, child, "2024-08-05", "100", "200000")
    _rep, row = _sale_row(world, child, "2024-08-05")
    assert row.cost_of_acquisition == D("20000.00")
    assert row.gain == D("180000.00")
    assert "speculative_same_day" in row.rule_ids
    assert row.rule_evidence == "unverified"


def test_same_day_match_in_broker_account_marks_sale_from_demat(world: World) -> None:
    inst = world.instrument(name="Share Ltd", isin="INE000A01011")
    demat = world.account(PAN_A, "CDSL-1")
    broker = world.account(PAN_A, "ZERODHA-1")
    with write_tx(world.conn):
        world.conn.execute("UPDATE accounts SET institution = 'CDSL' WHERE id = ?", (demat,))
        world.conn.execute(
            "UPDATE accounts SET kind = 'broker', institution = 'Zerodha' WHERE id = ?",
            (broker,),
        )
    world.buy(demat, inst, "2020-01-15", "100", "50000")
    _same_day_trade(world, broker, inst, "2024-08-01")
    world.sell(demat, inst, "2024-08-05", "100", "200000")
    _rep, row = _sale_row(world, inst, "2024-08-05")
    assert row.gain == D("150000.00")
    assert "speculative_same_day" in row.rule_ids
    assert row.rule_evidence == "unverified"


def test_same_day_match_after_demerger_does_not_mark_new_company_sale(world: World) -> None:
    parent = world.instrument(name="Parent Ltd", isin="INE000A01011")
    child = world.instrument(name="Child Ltd", isin="INE000A01012")
    world.buy(world.acc_a, parent, "2020-01-15", "100", "50000")
    _action(world, "DEMERGER", parent, child, "2024-07-01", share="40")
    # The same-day trade is on the old company after the demerger ex-date, so it is not carried
    # back to the resulting company.
    _same_day_trade(world, world.acc_a, parent, "2024-08-01")
    world.sell(world.acc_a, child, "2024-08-05", "100", "200000")
    _rep, row = _sale_row(world, child, "2024-08-05")
    assert "speculative_same_day" not in row.rule_ids
    assert row.rule_evidence == "verified"


def test_another_person_same_day_match_leaves_sale_verified(world: World) -> None:
    inst = world.instrument(name="Share Ltd", isin="INE000A01011")
    world.buy(world.acc_a, inst, "2020-01-15", "100", "50000")
    _same_day_trade(world, world.acc_a, inst, "2024-08-01")
    world.buy(world.acc_b, inst, "2020-01-15", "100", "50000")
    world.sell(world.acc_b, inst, "2024-08-05", "100", "200000")
    _rep, row = _sale_row(world, inst, "2024-08-05", pan=PAN_B)
    assert row.gain == D("150000.00")
    assert "speculative_same_day" not in row.rule_ids
    assert row.rule_evidence == "verified"


def test_same_day_match_carries_through_a_chain_of_mergers(world: World) -> None:
    a = world.instrument(name="A Ltd", isin="INE000A01011")
    b = world.instrument(name="B Ltd", isin="INE000A01012")
    c = world.instrument(name="C Ltd", isin="INE000A01013")
    world.buy(world.acc_a, a, "2020-01-15", "100", "50000")
    _same_day_trade(world, world.acc_a, a, "2024-05-01")
    _action(world, "MERGER", a, b, "2024-06-01")
    _action(world, "MERGER", b, c, "2024-07-01")
    world.sell(world.acc_a, c, "2024-08-05", "100", "200000")
    _rep, row = _sale_row(world, c, "2024-08-05")
    assert "speculative_same_day" in row.rule_ids
    assert row.rule_evidence == "unverified"


def test_same_day_match_carries_through_a_split_with_new_isin(world: World) -> None:
    old = world.instrument(name="Old ISIN Ltd", isin="INE000A01011")
    new = world.instrument(name="New ISIN Ltd", isin="INE000A01012")
    world.buy(world.acc_a, old, "2020-01-15", "100", "50000")
    _same_day_trade(world, world.acc_a, old, "2024-05-01")
    # A split with a new ISIN can be recorded as the split plus the ISIN change.
    create_action(
        world.conn,
        parse_draft(instrument_id=old, action_kind="SPLIT", ex_date="2024-06-01", ratio_num="2", ratio_den="1"),
    )
    create_action(
        world.conn,
        parse_draft(
            instrument_id=old,
            action_kind="ISIN_CHANGE",
            ex_date="2024-06-01",
            new_instrument_id=new,
        ),
    )
    world.sell(world.acc_a, new, "2024-08-05", "200", "200000")
    _rep, row = _sale_row(world, new, "2024-08-05")
    assert "speculative_same_day" in row.rule_ids
    assert row.rule_evidence == "unverified"


def test_a_circle_of_saved_actions_does_not_loop_forever(world: World) -> None:
    a = world.instrument(name="A Ltd", isin="INE000A01011")
    b = world.instrument(name="B Ltd", isin="INE000A01012")
    world.buy(world.acc_a, a, "2020-01-15", "100", "50000")
    _same_day_trade(world, world.acc_a, a, "2024-05-01")
    with write_tx(world.conn):
        for source, target, ex in ((a, b, "2024-06-01"), (b, a, "2024-07-01")):
            world.conn.execute(
                "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, "
                "ratio_den, new_instrument_id, detail, source, created_at) "
                "VALUES (?, 'MERGER', ?, '1', '1', ?, '{}', 'manual', '2026-01-01')",
                (source, ex, target),
            )
    world.sell(world.acc_a, a, "2024-08-05", "100", "200000")
    rep = realized_gains(load_ledger(world.conn, as_of=TODAY), FY, PAN_A)
    assert len(rep.rows) == 1
    assert "speculative_same_day" in rep.rows[0].rule_ids


def _two_demats(world: World) -> tuple[int, int]:
    one = world.account(PAN_A, "CDSL-1")
    two = world.account(PAN_A, "CDSL-2")
    with write_tx(world.conn):
        for account in (one, two):
            world.conn.execute("UPDATE accounts SET institution = 'CDSL' WHERE id = ?", (account,))
    return one, two


def test_same_day_match_in_a_separate_demat_does_not_mark_other_demat_sale(world: World) -> None:
    inst = world.instrument(name="Share Ltd", isin="INE000A01011")
    one, two = _two_demats(world)
    world.buy(one, inst, "2020-01-15", "100", "50000")
    world.buy(two, inst, "2020-01-15", "100", "50000")
    _same_day_trade(world, one, inst, "2024-08-01")
    world.sell(two, inst, "2024-08-05", "100", "200000")
    _rep, row = _sale_row(world, inst, "2024-08-05")
    assert row.gain == D("150000.00")
    assert "speculative_same_day" not in row.rule_ids
    assert row.rule_evidence == "verified"


def test_same_day_match_in_linked_broker_marks_linked_demat_only(world: World) -> None:
    inst = world.instrument(name="Share Ltd", isin="INE000A01011")
    one, two = _two_demats(world)
    broker = world.account(PAN_A, "ZERODHA-1")
    with write_tx(world.conn):
        world.conn.execute(
            "UPDATE accounts SET kind = 'broker', institution = 'Zerodha' WHERE id = ?", (broker,)
        )
    set_account_link(world.conn, broker, one)
    world.buy(one, inst, "2020-01-15", "100", "50000")
    world.buy(two, inst, "2020-01-15", "100", "50000")
    _same_day_trade(world, broker, inst, "2024-08-01")
    world.sell(one, inst, "2024-08-05", "100", "200000")
    world.sell(two, inst, "2024-08-05", "100", "200000")
    rep = realized_gains(load_ledger(world.conn, as_of=TODAY), FY, PAN_A)
    by_account = {r.account_id: r for r in rep.rows if r.instrument_id == inst}
    assert "speculative_same_day" in by_account[one].rule_ids
    assert by_account[one].rule_evidence == "unverified"
    assert "speculative_same_day" not in by_account[two].rule_ids
    assert by_account[two].rule_evidence == "verified"
